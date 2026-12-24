"""dfx pr guard: trusted-base policy plus author local-CI reports.

Stateless bot. Resolves optional `.github/pr-guard.json` from an immutable
default-branch revision to decide target-branch scope, then reads A38 policy
from the immutable pull-request base and author reports from pull-request
comments. Immutable PR-head trees/files (workflows, approved head policy,
proposed pr-guard config) are read through the base/target repository at the
exact validated head SHA so private-fork heads remain reachable. Never checks
out or executes pull-request code. Invoked event-driven (GitHub Actions) or
via explicit reconcile.
"""

from __future__ import annotations

import argparse
import base64
import json
import hashlib
import math
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Mapping, MutableMapping, Sequence

from .a38 import load_policy, report_fact_reasons, verify_report
from .a38_errors import (
    GuardError,
    RateLimitError,
    is_guard_error,
    is_rate_limit_error,
)
from .local_ci import LocalCiError, parse_comment
from .pr_guard_config import (
    _LOGIN_RE,
    BOT_SUFFIX,
    CONFIG_PATH as PR_GUARD_CONFIG_PATH,
    PrGuardConfigError,
    company_accounts,
    evaluate_a38_scope,
    load_pr_guard_config,
    one_review_for,
    public_ci_on_github,
)
from .readme_only import (
    GUARD_WORKFLOW_PATH,
    github_file_paths,
    list_pull_files,
    markdown_and_guard_docs_only,
    pull_is_guard_docs_only,
    pull_is_markdown_only,
    pull_markdown_and_guard_docs,
)
from . import local_ci_gate, object_ids

API_ORIGIN = "https://api.github.com"
API_HOST = "api.github.com"
POLICY_PATH = ".github/a38.json"
GUARD_MARKER = "<!-- PR-GUARD:A38:v1 -->"
APPROVAL_MARKER = "<!-- PR-GUARD:APPROVAL:v1 -->"
_APPROVAL_SUFFIX = " bytes changed vs base; a maintainer must approve the current head"
GUARD_DOCS = "docs/a38-guard.md"
POLICY_DOCS = "docs/a38.md"
CENTRAL_REPO = "DFXswiss/agent"
LOCAL_CI_BEGIN = "<!-- DFX-LOCAL-CI:v1 -->"
LOCAL_CI_END = "<!-- /DFX-LOCAL-CI:v1 -->"
LOCAL_CI_HINT_RE = re.compile(r"DFX-LOCAL-CI", re.IGNORECASE)
HEAD_SHA_RE = object_ids.FULL_RE
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
WORKFLOW_FILE_RE = re.compile(r"^\.github/workflows/[^/]+\.(yml|yaml)$")
_COAUTHOR_LINE_RE = re.compile(r"(?im)^[ \t]*Co-Authored-By:\s*(.+?)\s*$")
_TRAILER_EMAIL_RE = re.compile(r"<([^>]+)>")
# AI tool-attribution patterns come only from the adopter's configuration: the
# action input attribution_patterns, passed to the guard in this variable.
ATTRIBUTION_PATTERNS_ENV = "A38_ATTRIBUTION_PATTERNS"
_ATTRIBUTION_PATTERN_KEYS = ("tool_tokens", "session_headers", "noreply_emails")
_MAX_ATTRIBUTION_ENTRIES = 50
_MAX_ATTRIBUTION_ENTRY_CHARS = 100
# Tokens are matched as whole words, so both ends must be word characters.
_ATTRIBUTION_TOKEN_SHAPE_RE = re.compile(r"\w(?:\S*\w)?")
_ATTRIBUTION_PATTERNS_REASON = "AI attribution patterns are "
ATTRIBUTION_PATTERNS_MISSING = (
    _ATTRIBUTION_PATTERNS_REASON
    + "not configured: set the dfx pr guard input attribution_patterns"
)
GITHUB_ACTIONS_BOT_LOGIN = "github-actions[bot]"
# Public numeric id for github-actions[bot]; used only after /user is unavailable.
GITHUB_ACTIONS_BOT_ID = 41898282
MAX_COMMENT_PAGES_ITEMS = 2000
# GitHub's "List commits on a pull request" endpoint returns at most 250
# commits. Hitting the cap is treated as truncation (fail closed).
PULL_COMMITS_API_CAP = 250
MAX_STATUS_DESC = 140
MAX_COMMENT_BODY = 12000
MAX_FILE_BYTES = 1024 * 1024
MAX_API_BYTES = 16 * 1024 * 1024
NOT_APPLICABLE_DESCRIPTION = (
    "Not applicable: target branch excluded by pr-guard configuration."
)
HTTP_TIMEOUT_S = 30.0
GET_RETRIES = 3
RETRY_BACKOFF_S = 0.4
ASSESS_RETRIES = 3
_RETRYABLE_RACES = (
    "changed before publish",
    "changed before workflow approval",
    "changed before lifecycle",
)
SWEEP_RESERVE_FRACTION = 0.3
USER_AGENT = "dfx-pr-guard/1"

PR_TARGET_ACTIONS = frozenset(
    {"opened", "reopened", "synchronize", "edited", "ready_for_review"}
)
ISSUE_COMMENT_ACTIONS = frozenset({"created", "edited", "deleted"})

RequestFn = Callable[..., tuple[int, Any, dict[str, str]]]


class PullCommitsTruncatedError(GuardError):
    """A pull commit list reached GitHub's fixed API cap."""


def _is_guard_error(exc: BaseException) -> bool:
    return is_guard_error(exc)


def _is_retryable_race(exc: BaseException) -> bool:
    return _is_guard_error(exc) and any(
        marker in str(exc) for marker in _RETRYABLE_RACES
    )


def _reraise_rate_limit(exc: BaseException) -> None:
    """Keep a rate limit from being reported as a soft or authorisation failure."""
    if is_rate_limit_error(exc):
        raise exc


@dataclass(frozen=True)
class PullSnapshot:
    repo: str
    number: int
    state: str
    head_sha: str
    base_sha: str
    base_ref: str
    private: bool
    author_id: int
    author_login: str
    # GitHub user.type string from the pull author; empty when missing.
    # Write-ready waiver requires exactly "User" (bots/apps cannot grant it).
    author_type: str = ""
    head_repo: str = ""
    # Trusted repository default branch from base.repo.default_branch only.
    # Used to locate configuration; never a built-in scope rule by itself.
    # Empty is allowed for closed no-ops; open assessments fail closed without it.
    default_branch: str = ""
    # True only when GitHub reports draft is JSON true; missing/None/False → not draft.
    draft: bool = False
    title: str = ""
    body: str = ""
    # Further bases a local CI report may name besides ``base_sha``. Empty for
    # the guard workflow (``fetch_pull``): a report names ``base_sha``. The
    # approval gate judges against the current tip of the base branch and
    # also takes a report made on the base GitHub recorded for the head
    # (ADR-871 section 7), so a report does not go stale whenever the base
    # branch moves.
    report_bases: tuple[str, ...] = ()
    # The base a covering review head must be after (the review rule's
    # "after the pull request base"); empty: ``base_sha``. The approval gate
    # gives the merge base of the head and the current tip, which every
    # commit of the pull request is after. REVIEW.md still binds as
    # ``base_sha`` holds it.
    review_base_sha: str = ""


@dataclass(frozen=True)
class DraftHold:
    """Newest person who set the pull request to draft without a later release."""

    actor_id: int
    login: str
    created_at: str


@dataclass(frozen=True)
class TrustedGuardConfig:
    """Resolved `.github/pr-guard.json` from an immutable default-branch revision."""

    trusted_default_branch: str
    config_revision: str
    config: Mapping[str, Any] | None
    raw_bytes: bytes | None
    decision: str
    reason: str

    @property
    def fingerprint(self) -> str:
        if self.raw_bytes is None:
            return "missing"
        return hashlib.sha256(self.raw_bytes).hexdigest()


@dataclass
class Assessment:
    ok: bool
    status: str
    reasons: list[str] = field(default_factory=list)
    mode: str = "enforce"
    repo: str = ""
    pr: int = 0
    head_sha: str = ""
    base_sha: str = ""
    base_ref: str = ""
    head_repo: str = ""
    default_branch: str = ""
    trusted_default_branch: str = ""
    config_revision: str = ""
    config_fingerprint: str = ""
    scope_decision: str = ""
    # Trusted scope evaluation reason (audit). Kept separate from report failure reasons.
    scope_reason: str = ""
    report_fingerprint: str = ""
    approval_fingerprint: str = ""
    policy_sha: str = ""
    private: bool = False
    required_names: list[str] = field(default_factory=list)
    standard_url: str = ""
    policy_url: str = ""
    guard_docs_url: str = ""
    report_status: str | None = None
    closed: bool = False
    context: str = ""
    observe_context: str = ""
    state_for_status: str = "failure"
    description: str = ""
    comment_body: str = ""
    skip_publish: bool = False
    dry_run: bool = False
    writes: list[str] = field(default_factory=list)
    workflow_approval_enabled: bool = False
    workflow_approvals: list[dict[str, Any]] = field(default_factory=list)
    environment_approval_enabled: bool = False
    environment_approvals: list[dict[str, Any]] = field(default_factory=list)
    _auth_comment: dict[str, Any] | None = field(default=None, repr=False, compare=False)
    manual_workflows: list[dict[str, Any]] = field(default_factory=list)
    ci_results: list[dict[str, Any]] = field(default_factory=list)
    lifecycle_enabled: bool = False
    lifecycle: dict[str, Any] = field(default_factory=dict)
    draft: bool = False
    # Author-report waiver: write collaborator (also holds Ready) or markdown-only
    # / guard-docs (report/suite only; does not hold Ready through red CI).
    write_ready: bool = False
    write_ready_reason: str = ""
    # False until assess_pull runs the review gate. Closed and excluded
    # pulls set True because the gate does not apply.
    review_ok: bool = False
    review_reasons: list[str] = field(default_factory=list)
    # Heads named by the review comments the gate selected. Empty when the
    # gate found no such comment for that run.
    review_first_head: str = ""
    review_first_created_at: str = ""
    review_second_head: str = ""
    # In-memory webhook sender for this reconcile; not serialized.
    event_actor: tuple[int, str] | None = None
    hard_fail: bool = False
    title: str = ""
    body: str = ""
    # True when the author-report gate passed before the review gate.
    # Workflow approval still requires review_ok. Not a deploy approval.
    report_gate_ok: bool = False

    def to_json(self) -> dict[str, Any]:
        trusted = self.trusted_default_branch or self.default_branch
        return {
            "ok": self.ok,
            "status": self.status,
            "reasons": list(self.reasons),
            "mode": self.mode,
            "repo": self.repo,
            "pr": self.pr,
            "head": self.head_sha,
            "base": self.base_sha,
            "base_ref": self.base_ref,
            "default_branch": self.default_branch,
            "trusted_default_branch": trusted,
            "config_revision": self.config_revision,
            "scope_decision": self.scope_decision,
            "scope_reason": self.scope_reason,
            "policy_revision": self.policy_sha,
            "standard_url": self.standard_url,
            "policy_url": self.policy_url,
            "guard_docs_url": self.guard_docs_url,
            "private": self.private,
            "required_names": list(self.required_names),
            "context": self.context,
            "observe_context": self.observe_context,
            "state": self.state_for_status,
            "description": self.description,
            "closed": self.closed,
            "draft": self.draft,
            "write_ready": self.write_ready,
            "write_ready_reason": self.write_ready_reason,
            "review_ok": self.review_ok,
            "review_reasons": list(self.review_reasons),
            "review_first_head": self.review_first_head,
            "review_first_created_at": self.review_first_created_at,
            "review_second_head": self.review_second_head,
            "hard_fail": self.hard_fail,
            "skip_publish": self.skip_publish,
            "dry_run": self.dry_run,
            "writes": list(self.writes),
            "workflow_approvals": list(self.workflow_approvals),
            "environment_approvals": list(self.environment_approvals),
            "manual_workflows": list(self.manual_workflows),
            "ci_results": list(self.ci_results),
            "lifecycle": dict(self.lifecycle),
            "comment_body": self.comment_body,
        }


def _token_from_env(env: Mapping[str, str] | None = None) -> str:
    source = env if env is not None else os.environ
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        value = source.get(key, "")
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise GuardError("GH_TOKEN or GITHUB_TOKEN is required")


def _validate_repo(repo: str) -> str:
    if not isinstance(repo, str) or REPO_RE.match(repo) is None:
        raise GuardError("repo must be owner/name")
    return repo


def _validate_sha(value: str, label: str) -> str:
    if not isinstance(value, str) or HEAD_SHA_RE.match(value.lower()) is None:
        raise GuardError(f"{label} must be a 40- or 64-character lowercase hex SHA")
    return value.lower()


def _validate_runtime_revision(value: str) -> str:
    if not isinstance(value, str) or HEAD_SHA_RE.fullmatch(value) is None:
        raise GuardError(
            "A38_RUNTIME_REVISION must be a 40- or 64-character lowercase hexadecimal "
            "commit SHA; moving tags and branch refs are unsupported"
        )
    return value


def resolve_runtime_revision(
    env: Mapping[str, str] | None = None,
    *,
    module_file: str | os.PathLike[str] | None = None,
) -> str:
    """Return the immutable revision of the loaded guard implementation.

    An explicit environment value is the packaged/composite contract. The only
    fallback is this module at the exact source-tree path in its own Git worktree.
    It never discovers a repository from the caller's current directory or by
    walking parents of an installed package.
    """
    source_env = env if env is not None else os.environ
    explicit = source_env.get("A38_RUNTIME_REVISION")
    if explicit is not None:
        return _validate_runtime_revision(explicit)

    loaded_file = Path(module_file or __file__).resolve()
    try:
        root = loaded_file.parents[2]
    except IndexError as exc:
        raise GuardError(
            "A38 runtime revision is unavailable; set A38_RUNTIME_REVISION to "
            "the trusted 40- or 64-character runtime commit SHA"
        ) from exc
    expected_file = (root / "src" / "agent_cli" / "a38_guard.py").resolve()
    git_dir = root / ".git"
    if loaded_file != expected_file or not git_dir.is_dir():
        raise GuardError(
            "A38 runtime revision is unavailable for this installed runtime; "
            "set A38_RUNTIME_REVISION to the trusted 40- or 64-character runtime commit SHA"
        )

    git_env = {
        key: value
        for key, value in source_env.items()
        if not key.startswith("GIT_") and key not in {"GH_TOKEN", "GITHUB_TOKEN"}
    }
    prefix = [
        "git",
        "-C",
        str(root),
        f"--git-dir={git_dir}",
        f"--work-tree={root}",
    ]

    def git_output(*args: str) -> str:
        try:
            completed = subprocess.run(
                [*prefix, *args],
                cwd=root,
                env=git_env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise GuardError(
                "cannot determine the trusted A38 source runtime revision; "
                "set A38_RUNTIME_REVISION explicitly"
            ) from exc
        if completed.returncode != 0:
            raise GuardError(
                "cannot determine the trusted A38 source runtime revision; "
                "set A38_RUNTIME_REVISION explicitly"
            )
        return completed.stdout.strip()

    top_level = git_output("rev-parse", "--show-toplevel")
    if not top_level:
        raise GuardError("A38 source runtime returned an empty Git top-level path")
    try:
        actual_root = Path(top_level).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise GuardError("A38 source runtime returned an invalid Git top-level path") from exc
    if actual_root != root:
        raise GuardError("A38 source runtime Git top-level does not match its module root")
    return _validate_runtime_revision(git_output("rev-parse", "HEAD"))


def _validate_base_for_context(base_ref: str) -> str:
    if not isinstance(base_ref, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,74}", base_ref):
        raise GuardError("base ref must be a bounded branch name (1–75 characters)")
    if ".." in base_ref or "//" in base_ref or base_ref.endswith(("/", ".", ".lock")):
        raise GuardError("invalid base branch name")
    return base_ref


# What Git itself refuses inside a ref name, plus the control range and DEL.
_REF_FORBIDDEN_CHARS = frozenset(
    " ~^:?*[\\\x7f" + "".join(chr(code) for code in range(0x20))
)


def _validate_head_branch(head_branch: str) -> str:
    """A head branch bounded for a query, not for a status context.

    Deliberately separate from ``_validate_base_for_context``: that bound is 75 characters
    because the value ends up in a status context name. Reusing it here rejected valid long
    fork branches, which is the case this lookup exists to resolve.

    Shaped after Git's own ref rules rather than an ASCII allow-list. The value is
    percent-encoded with ``safe=""`` before it reaches the query, so encoding is what keeps
    it from adding a parameter; an allow-list only has to reject what Git rejects, and a
    narrow one dropped valid names such as ``_topic`` or a branch containing ``&``.
    """
    if not isinstance(head_branch, str) or not 1 <= len(head_branch) <= 255:
        raise GuardError("head branch must be a bounded branch name (1–255 characters)")
    if any(ch in _REF_FORBIDDEN_CHARS for ch in head_branch):
        raise GuardError("invalid head branch name")
    if (
        ".." in head_branch
        or "//" in head_branch
        or "@{" in head_branch
        or "/." in head_branch
        or head_branch == "@"
        or head_branch.startswith((".", "/", "-"))
        or head_branch.endswith(("/", ".", ".lock"))
    ):
        raise GuardError("invalid head branch name")
    return head_branch


def status_context_enforce(base_ref: str) -> str:
    branch = _validate_base_for_context(base_ref)
    return f"A38 / report ({branch})"


def status_context_observe(base_ref: str) -> str:
    branch = _validate_base_for_context(base_ref)
    return f"A38 / report (observe: {branch})"


def truncate_desc(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= MAX_STATUS_DESC:
        return text
    return text[: MAX_STATUS_DESC - 1] + "…"


def looks_like_report(body: str | None) -> bool:
    """True when a comment looks like a local-CI report (valid or malformed)."""
    if not isinstance(body, str) or not body:
        return False
    if LOCAL_CI_BEGIN in body or LOCAL_CI_END in body:
        return True
    return LOCAL_CI_HINT_RE.search(body) is not None


class AttributionPatternsError(ValueError):
    """The attribution patterns are missing or invalid; the message is the hard-fail reason."""


@dataclass(frozen=True)
class AttributionPatterns:
    """Compiled AI tool-attribution matchers built from configured literals."""

    tool_word: re.Pattern[str]
    generated_with: re.Pattern[str]
    session_header: re.Pattern[str]
    noreply_email: re.Pattern[str]


def _invalid_attribution_patterns(detail: str) -> AttributionPatternsError:
    return AttributionPatternsError(f"{_ATTRIBUTION_PATTERNS_REASON}invalid: {detail}")


def _attribution_entries(raw: Mapping[str, Any], key: str) -> list[str]:
    values = raw[key]
    if not isinstance(values, list) or not values:
        raise _invalid_attribution_patterns(f"{key} must be a non-empty list of strings")
    if len(values) > _MAX_ATTRIBUTION_ENTRIES:
        raise _invalid_attribution_patterns(
            f"{key} has more than {_MAX_ATTRIBUTION_ENTRIES} entries"
        )
    for index, value in enumerate(values):
        label = f"{key}[{index}]"
        if not isinstance(value, str) or not value:
            raise _invalid_attribution_patterns(f"{label} must be a non-empty string")
        if len(value) > _MAX_ATTRIBUTION_ENTRY_CHARS:
            raise _invalid_attribution_patterns(
                f"{label} is longer than {_MAX_ATTRIBUTION_ENTRY_CHARS} characters"
            )
        if re.search(r"\s", value):
            raise _invalid_attribution_patterns(f"{label} contains whitespace")
        if key == "tool_tokens" and not _ATTRIBUTION_TOKEN_SHAPE_RE.fullmatch(value):
            raise _invalid_attribution_patterns(
                f"{label} must start and end with a letter, digit or underscore"
            )
        if key == "session_headers" and ":" in value:
            raise _invalid_attribution_patterns(f"{label} must not contain ':'")
        if key == "noreply_emails" and "@" not in value:
            raise _invalid_attribution_patterns(f"{label} must contain '@'")
    return values


def parse_attribution_patterns(raw: str | None) -> AttributionPatterns:
    """Validate the JSON value of the ``attribution_patterns`` input and compile it.

    Entries are literals, never regular expressions. An empty value means the
    input is not configured. Raises ``AttributionPatternsError``.
    """
    if raw is None or not raw.strip():
        raise AttributionPatternsError(ATTRIBUTION_PATTERNS_MISSING)
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise _invalid_attribution_patterns("not valid JSON") from exc
    if not isinstance(data, dict):
        raise _invalid_attribution_patterns("must be a JSON object")
    for key in data:
        if key not in _ATTRIBUTION_PATTERN_KEYS:
            raise _invalid_attribution_patterns(f"unknown key {key[:40]!r}")
    for key in _ATTRIBUTION_PATTERN_KEYS:
        if key not in data:
            raise _invalid_attribution_patterns(f"missing key {key!r}")
    tokens, headers, emails = (
        "|".join(re.escape(entry) for entry in _attribution_entries(data, key))
        for key in _ATTRIBUTION_PATTERN_KEYS
    )
    return AttributionPatterns(
        tool_word=re.compile(rf"(?i)\b(?:{tokens})\b"),
        generated_with=re.compile(
            rf"(?i)(?<![A-Za-z0-9_])generated[ \t]+with\b[^\n]*\b(?:{tokens})\b"
        ),
        session_header=re.compile(rf"(?im)^[ \t]*(?:{headers}):"),
        noreply_email=re.compile(rf"(?i)(?:{emails})"),
    )


def attribution_patterns_from_env() -> AttributionPatterns:
    """Patterns from ``A38_ATTRIBUTION_PATTERNS``, like ``A38_ACTOR_APP_SLUG`` read
    from the process environment."""
    return parse_attribution_patterns(os.environ.get(ATTRIBUTION_PATTERNS_ENV))


def _coauthor_line_is_ai(text: str, patterns: AttributionPatterns) -> bool:
    """True when a Co-Authored-By line names a configured tool or noreply address.

    Tool tokens are matched in the display-name portion only, not in mailbox domains.
    """
    for match in _COAUTHOR_LINE_RE.finditer(text):
        rest = match.group(1)
        email_m = _TRAILER_EMAIL_RE.search(rest)
        if email_m:
            email = email_m.group(1).strip()
            name = rest[: email_m.start()].strip()
        else:
            stripped = rest.strip()
            looks_like_email = "@" in stripped and " " not in stripped
            email = stripped if looks_like_email else ""
            name = "" if looks_like_email else stripped
        if email and patterns.noreply_email.fullmatch(email):
            return True
        if name and patterns.tool_word.search(name):
            return True
    return False


def find_tool_attribution(
    text: str | None, *, source: str, patterns: AttributionPatterns
) -> list[str]:
    """Return reason strings for AI tool-attribution markers in ``text``.

    Pure: no I/O. Empty when ``text`` is missing or clean. ``source`` is a short
    location label included in each reason (e.g. ``PR body``, ``commit abcdef0
    message``). ``patterns`` are the configured matchers.
    """
    if not isinstance(text, str):
        return []
    reasons: list[str] = []
    if _coauthor_line_is_ai(text, patterns):
        reasons.append(f"{source}: AI co-author trailer")
    if patterns.session_header.search(text):
        reasons.append(f"{source}: AI session header")
    if patterns.generated_with.search(text):
        reasons.append(f"{source}: generated-with banner")
    source_l = source.lower()
    is_identity = "author" in source_l or "committer" in source_l
    if is_identity:
        stripped = text.strip()
        looks_like_email = "@" in stripped and " " not in stripped and "<" not in stripped
        if looks_like_email:
            if patterns.noreply_email.fullmatch(stripped):
                reasons.append(f"{source}: AI author identity")
        elif patterns.tool_word.search(text):
            reasons.append(f"{source}: AI author identity")
    return reasons


def pick_latest_author_report(
    comments: Sequence[Mapping[str, Any]], author_id: int
) -> Mapping[str, Any] | None:
    """Newest report-like comment by the PR author, ordered by (created_at, id).

    ``updated_at`` is ignored. An edit does not make a comment newer.
    """
    from .a38_review import _utc

    candidates: list[tuple[str, int, Mapping[str, Any]]] = []
    for comment in comments:
        user = comment.get("user") or {}
        if not isinstance(user, Mapping):
            continue
        uid = user.get("id")
        if uid != author_id:
            continue
        body = comment.get("body")
        if not looks_like_report(body if isinstance(body, str) else None):
            continue
        created_raw = comment.get("created_at")
        if not isinstance(created_raw, str) or _utc(created_raw) is None:
            continue
        cid = comment.get("id")
        if not isinstance(cid, int):
            continue
        candidates.append((created_raw, cid, comment))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (_utc(item[0]), item[1]))
    return candidates[-1][2]


def choose_author_report(
    comments: Sequence[Mapping[str, Any]],
    author_id: int,
    *,
    committed_at: str | None,
    meets: Callable[[str], bool],
) -> tuple[Mapping[str, Any] | None, str | None]:
    """Newest author report that meets the requirements and is younger than the head.

    Age is ``created_at`` only, strictly after the head commit. An edit does not
    count. A newer comment that fails leaves an older qualifying comment in
    place. Mixed report-and-review comments are not candidates. When none
    qualify, the newest post-commit report is returned so its failure can be
    shown. The second value is an absence reason when no comment is returned.
    """
    from .a38_review import _utc, mixes_report_and_review

    committed = _utc(committed_at) if isinstance(committed_at, str) else None
    if committed is None:
        return None, "report commit time unavailable"
    report_like = False
    mixed_after_head = False
    eligible: list[tuple[Any, int, Mapping[str, Any]]] = []
    for comment in comments:
        user = comment.get("user") or {}
        if not isinstance(user, Mapping) or user.get("id") != author_id:
            continue
        body = comment.get("body")
        text = body if isinstance(body, str) else None
        created_raw = comment.get("created_at")
        created = _utc(created_raw) if isinstance(created_raw, str) else None
        if mixes_report_and_review(text):
            if created is not None and created > committed:
                mixed_after_head = True
            continue
        if not looks_like_report(text):
            continue
        report_like = True
        cid = comment.get("id")
        if created is None or not isinstance(cid, int) or created <= committed:
            continue
        eligible.append((created, cid, comment))
    if not eligible:
        if mixed_after_head:
            return None, "local CI report and review record must be separate comments"
        if not report_like:
            return None, None
        return None, "author report comment is not newer than the head commit"
    eligible.sort(key=lambda item: (item[0], item[1]), reverse=True)
    newest_failure: Mapping[str, Any] | None = None
    for _created, _cid, comment in eligible:
        body = comment.get("body")
        if isinstance(body, str) and meets(body):
            return comment, None
        if newest_failure is None:
            newest_failure = comment
    return newest_failure, None


def _parse_link_rel(link_header: str | None, rel: str) -> str | None:
    """Return the URL for rel (next, prev, last, first) from a GitHub Link header."""
    if not link_header:
        return None
    quoted = f'rel="{rel}"'
    unquoted = f"rel={rel}"
    for part in link_header.split(","):
        section = part.strip()
        if quoted not in section and unquoted not in section:
            continue
        start = section.find("<")
        end = section.find(">")
        if start < 0 or end < 0 or end <= start + 1:
            continue
        return section[start + 1 : end]
    return None


def _parse_link_next(link_header: str | None) -> str | None:
    return _parse_link_rel(link_header, "next")


def _same_first_page(url: str, first_url: str) -> bool:
    """True when *url* is page 1 of the same resource as the discovery GET."""
    left = urllib.parse.urlparse(url)
    right = urllib.parse.urlparse(first_url)
    if (left.scheme, left.netloc, left.path) != (right.scheme, right.netloc, right.path):
        return False

    def parts(parsed: urllib.parse.ParseResult) -> tuple[tuple[tuple[str, str], ...], str]:
        page = "1"
        rest: list[tuple[str, str]] = []
        for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
            if key == "page":
                page = value or "1"
            else:
                rest.append((key, value))
        return tuple(rest), page

    left_q, left_page = parts(left)
    right_q, right_page = parts(right)
    return left_q == right_q and left_page == "1" and right_page == "1"


def _ensure_api_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != API_HOST or parsed.port not in {None, 443}:
        raise GuardError(f"refusing non-{API_HOST} URL: {parsed.hostname!r}")
    if parsed.username or parsed.password:
        raise GuardError("refusing URL with embedded credentials")
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse automatic redirects so Authorization never leaves api.github.com."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        raise GuardError(f"refusing HTTP redirect ({code}) to {newurl!r}")


_OPENER = urllib.request.build_opener(_NoRedirect)


def _header_ci(headers: Mapping[str, Any], name: str) -> tuple[bool, Any]:
    want = name.lower()
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == want:
            return True, value
    return False, None


_POOL_HEADER_NAMES = (
    "x-ratelimit-used",
    "x-ratelimit-remaining",
    "x-ratelimit-limit",
    "x-ratelimit-reset",
)


def _remaining_is_zero(headers: Mapping[str, Any]) -> bool:
    present, remaining = _header_ci(headers, "x-ratelimit-remaining")
    if not present:
        return False
    if type(remaining) is int and remaining == 0:
        return True
    return isinstance(remaining, str) and remaining.strip() == "0"


def _is_rate_limit_response(status: int, data: Any, headers: Mapping[str, Any]) -> bool:
    if status == 429:
        return True
    if status != 403:
        return False
    present, _retry_after = _header_ci(headers, "retry-after")
    if present:
        return True
    if _remaining_is_zero(headers):
        return True
    if isinstance(data, dict):
        message = data.get("message")
        if isinstance(message, str) and "rate limit" in message.lower():
            return True
    return False


def _is_primary_rate_limit(status: int, data: Any, headers: Mapping[str, Any]) -> bool:
    """Primary pool exhaustion. The reset can be an hour away, so do not retry."""
    return _is_rate_limit_response(status, data, headers) and _remaining_is_zero(headers)


def _reset_epoch(headers: Mapping[str, Any]) -> int | None:
    present, reset = _header_ci(headers, "x-ratelimit-reset")
    if not present:
        return None
    whole = _whole_nonneg_seconds(reset)
    if whole is not None:
        return whole
    epoch = _epoch_seconds(reset)
    if epoch is None or not math.isfinite(epoch) or epoch < 0:
        return None
    try:
        return int(round(epoch))
    except (OverflowError, ValueError):
        return None


def _retry_after_epoch(headers: Mapping[str, Any], now_ts: float) -> int | None:
    present, retry_after = _header_ci(headers, "retry-after")
    if not present:
        return None
    seconds = _whole_nonneg_seconds(retry_after)
    if seconds is None:
        return None
    try:
        return math.ceil(now_ts + seconds)
    except (OverflowError, ValueError):
        return None


def _rate_limit_deadline(
    headers: Mapping[str, Any], *, now: float | None = None
) -> tuple[datetime | None, int | None]:
    """When the limit lifts, from ``x-ratelimit-reset`` or ``retry-after``.

    A primary limit prefers the reset epoch. A secondary limit prefers
    ``retry-after`` seconds from now, then the reset epoch when that is the
    only clock the response carried.
    """
    now_ts = time.time() if now is None else now
    reset = _utc_deadline(_reset_epoch(headers))
    after = _utc_deadline(_retry_after_epoch(headers, now_ts))
    if _remaining_is_zero(headers) and reset[0] is not None:
        return reset
    if after[0] is not None:
        return after
    return reset


def _utc_deadline(epoch: int | None) -> tuple[datetime | None, int | None]:
    """The epoch as a UTC time, or no time when it is not representable."""
    if epoch is None:
        return None, None
    try:
        return datetime.fromtimestamp(epoch, tz=timezone.utc), epoch
    except (OSError, OverflowError, ValueError):
        return None, None


def _rate_limit_phrase(retry_at: datetime | None) -> str:
    if retry_at is None:
        return "rate limited"
    return f"rate limited until {retry_at.strftime('%H:%M')} UTC"


def _retry_at_text(retry_at: datetime | None) -> str | None:
    if retry_at is None:
        return None
    return retry_at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _rate_limit_error(status: int, url: str, headers: Mapping[str, Any]) -> RateLimitError:
    path = urllib.parse.urlparse(url).path or url
    retry_at, retry_epoch = _rate_limit_deadline(headers)
    phrase = _rate_limit_phrase(retry_at)
    return RateLimitError(
        f"GitHub API {phrase} ({status}) for {path}",
        retry_at=retry_at,
        retry_epoch=retry_epoch,
    )


def _endpoint_family(url: str) -> str:
    """Group one REST path for the run cost line.

    ``git/trees`` and ``actions/runs`` keep the two-segment family. A
    ``statuses`` segment is its own family. Everything else uses the first
    segment after ``/repos/{owner}/{name}``, or the first segment of any
    other path.
    """
    path = urllib.parse.urlparse(url).path
    parts = [part for part in path.split("/") if part]
    if len(parts) >= 3 and parts[0] == "repos":
        rest = parts[3:]
    else:
        rest = parts
    if not rest:
        return "other"
    if rest[0] == "git" and len(rest) >= 2:
        return f"git/{rest[1]}"
    if rest[0] == "actions" and len(rest) >= 2:
        return f"actions/{rest[1]}"
    if "statuses" in rest:
        return "statuses"
    return rest[0]


def _pool_sample(headers: Mapping[str, Any]) -> dict[str, str]:
    sample: dict[str, str] = {}
    for name in _POOL_HEADER_NAMES:
        present, value = _header_ci(headers, name)
        if not present or value is None or type(value) is bool:
            continue
        if isinstance(value, str):
            text = value.strip()
        elif isinstance(value, (int, float)):
            text = str(value)
        else:
            continue
        if text:
            sample[name] = text
    return sample


def _format_pool(sample: Mapping[str, str] | None) -> str:
    if not sample:
        return "-"
    parts = [f"{name}={sample[name]}" for name in _POOL_HEADER_NAMES if name in sample]
    return ",".join(parts) if parts else "-"


def _format_api_cost(api: Any | None) -> str:
    raw_count = getattr(api, "request_count", None)
    count = raw_count if type(raw_count) is int and raw_count >= 0 else 0
    raw_families = getattr(api, "requests_by_family", None)
    families = (
        raw_families
        if isinstance(raw_families, Mapping)
        and all(
            isinstance(name, str) and type(value) is int
            for name, value in raw_families.items()
        )
        else {}
    )
    if families:
        family_text = ",".join(f"{name}:{families[name]}" for name in sorted(families))
    else:
        family_text = "-"
    raw_first = getattr(api, "pool_first", None)
    raw_last = getattr(api, "pool_last", None)
    first = raw_first if isinstance(raw_first, Mapping) else None
    last = raw_last if isinstance(raw_last, Mapping) else None
    return (
        "a38-guard: api cost "
        f"requests={count} families={family_text} "
        f"pool_first={_format_pool(first)} pool_last={_format_pool(last)}"
    )


def _print_api_cost(api: Any | None) -> None:
    print(_format_api_cost(api), file=sys.stderr, flush=True)


def _whole_nonneg_seconds(value: Any) -> int | None:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()) is not None:
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _sweep_budget_low(api: Any) -> tuple[int, int] | None:
    sample = getattr(api, "pool_last", None)
    if not isinstance(sample, Mapping):
        return None
    remaining = _whole_nonneg_seconds(sample.get("x-ratelimit-remaining"))
    limit = _whole_nonneg_seconds(sample.get("x-ratelimit-limit"))
    if (
        remaining is None
        or limit is None
        or limit == 0
        or remaining >= limit * SWEEP_RESERVE_FRACTION
    ):
        return None
    return remaining, limit


def _epoch_seconds(value: Any) -> float | None:
    if type(value) is bool:
        return None
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except OverflowError:
            return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return float(stripped)
        except (OverflowError, ValueError):
            return None
    return None


def _rate_limit_sleep_s(headers: Mapping[str, Any], attempt: int) -> float:
    short = RETRY_BACKOFF_S * (attempt + 1)
    present, retry_after = _header_ci(headers, "retry-after")
    if present:
        seconds = _whole_nonneg_seconds(retry_after)
        if seconds is None:
            return short
        return min(60, seconds)
    present, reset = _header_ci(headers, "x-ratelimit-reset")
    if present:
        epoch = _epoch_seconds(reset)
        if epoch is None:
            return short
        delta = epoch - time.time()
        if delta <= 0:
            return short
        return min(60, delta)
    return short


def _github_api_denied(status: int, path: str, data: Any) -> str:
    text = f"GitHub API denied ({status}) for {path}"
    if isinstance(data, dict):
        message = data.get("message")
        if isinstance(message, str) and message:
            return f"{text}: {message}"
    return text


def default_request(
    method: str,
    url: str,
    *,
    token: str,
    body: bytes | None = None,
    timeout: float = HTTP_TIMEOUT_S,
) -> tuple[int, Any, dict[str, str]]:
    """HTTPS request to api.github.com. Does not follow redirects."""
    safe = _ensure_api_url(url)
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(safe, data=body, headers=headers, method=method.upper())
    try:
        with _OPENER.open(req, timeout=timeout) as resp:  # noqa: S310 — host checked
            raw = resp.read(MAX_API_BYTES + 1)
            if len(raw) > MAX_API_BYTES:
                raise GuardError("GitHub API response exceeds size limit")
            header_map = {k.lower(): v for k, v in resp.headers.items()}
            status = getattr(resp, "status", None) or resp.getcode()
            if not raw:
                return int(status), None, header_map
            ctype = header_map.get("content-type", "")
            if "json" in ctype or raw[:1] in (b"{", b"["):
                try:
                    return int(status), json.loads(raw.decode("utf-8")), header_map
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise GuardError(f"GitHub API returned invalid JSON: {exc}") from exc
            return int(status), raw.decode("utf-8", errors="replace"), header_map
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_API_BYTES + 1) if hasattr(exc, "read") else b""
        if len(raw) > MAX_API_BYTES:
            raise GuardError("GitHub API error response exceeds size limit")
        header_map = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        payload: Any
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = raw.decode("utf-8", errors="replace") if raw else None
        return int(exc.code), payload, header_map
    except urllib.error.URLError as exc:
        raise GuardError(f"GitHub API request failed: {exc}") from exc


class GitHubApi:
    """Injectable GitHub API client restricted to api.github.com."""

    def __init__(
        self,
        token: str,
        *,
        request_fn: RequestFn | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        if not token or not isinstance(token, str):
            raise GuardError("token must be a non-empty string")
        self._token = token
        self._request_fn = request_fn or (
            lambda method, url, body=None: default_request(
                method, url, token=self._token, body=body
            )
        )
        self._sleep = sleep_fn or time.sleep
        self._own_id: int | None = None
        self._own_login: str | None = None
        self._immutable_cache: dict[str, tuple[int, Any, dict[str, str]]] = {}
        self.request_count = 0
        self.requests_by_family: dict[str, int] = {}
        # None until the first response. An empty dict is a response that
        # carried none of the four pool headers.
        self.pool_first: dict[str, str] | None = None
        self.pool_last: dict[str, str] | None = None
        self._rate_limit: RateLimitError | None = None

    def _count_request(self, url: str) -> None:
        family = _endpoint_family(url)
        self.request_count += 1
        self.requests_by_family[family] = self.requests_by_family.get(family, 0) + 1

    def _note_pool(self, url: str, headers: Mapping[str, Any]) -> None:
        resource_present, resource = _header_ci(headers, "x-ratelimit-resource")
        if resource_present and not (
            isinstance(resource, str) and resource.strip().lower() == "core"
        ):
            return
        if not resource_present and urllib.parse.urlparse(url).path == "/graphql":
            return
        sample = _pool_sample(headers)
        if self.pool_first is None:
            self.pool_first = sample
        self.pool_last = sample

    def request(
        self,
        method: str,
        path_or_url: str,
        *,
        body: Any | None = None,
        retry: bool | None = None,
    ) -> tuple[int, Any, dict[str, str]]:
        # A primary limit already stopped this run. Do not send another request.
        if self._rate_limit is not None:
            raise self._rate_limit
        if path_or_url.startswith("https://"):
            url = _ensure_api_url(path_or_url)
        else:
            if not path_or_url.startswith("/"):
                raise GuardError("API path must start with /")
            url = API_ORIGIN + path_or_url
        raw_body = None if body is None else json.dumps(body).encode("utf-8")
        method_u = method.upper()
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)
        existing_immutable = method_u == "GET" and (
            ("/contents/" in parsed.path and HEAD_SHA_RE.fullmatch(query.get("ref", [""])[0]) is not None)
            or re.search(rf"/git/trees/{object_ids.FULL}$", parsed.path) is not None
            or re.search(rf"/git/blobs/{object_ids.FULL}$", parsed.path) is not None
        )
        commit_match = (
            re.search(
                rf"^/repos/[^/]+/[^/]+/commits/({object_ids.FULL})$", parsed.path
            )
            if method_u == "GET"
            else None
        )
        sha_immutable = commit_match is not None
        immutable = existing_immutable or sha_immutable
        if immutable and url in self._immutable_cache:
            return self._immutable_cache[url]
        do_retry = retry if retry is not None else method_u == "GET"
        attempts = GET_RETRIES if do_retry else 1
        last_exc: Exception | None = None
        for attempt in range(attempts):
            if self._rate_limit is not None:
                raise self._rate_limit
            self._count_request(url)
            try:
                status, data, headers = self._request_fn(method_u, url, raw_body)
            except Exception as exc:  # noqa: BLE001 — convert to loud GuardError
                if is_rate_limit_error(exc) or _is_guard_error(exc):
                    raise
                last_exc = exc
                if attempt + 1 >= attempts:
                    raise GuardError(f"GitHub API {method_u} failed: {exc}") from exc
                self._sleep(RETRY_BACKOFF_S * (attempt + 1))
                continue
            self._note_pool(url, headers)
            if _is_primary_rate_limit(status, data, headers):
                error = _rate_limit_error(status, url, headers)
                resource_present, resource = _header_ci(
                    headers, "x-ratelimit-resource"
                )
                if not resource_present or (
                    isinstance(resource, str)
                    and resource.strip().lower() == "core"
                ):
                    self._rate_limit = error
                raise error
            if status in {502, 503, 504} and do_retry and attempt + 1 < attempts:
                self._sleep(RETRY_BACKOFF_S * (attempt + 1))
                continue
            if (
                _is_rate_limit_response(status, data, headers)
                and do_retry
                and attempt + 1 < attempts
            ):
                self._sleep(_rate_limit_sleep_s(headers, attempt))
                continue
            if _is_rate_limit_response(status, data, headers):
                self._rate_limit = _rate_limit_error(status, url, headers)
                raise self._rate_limit
            result = (status, data, headers)
            matching_commit = (
                commit_match is not None
                and status == 200
                and isinstance(data, Mapping)
                and isinstance(data.get("sha"), str)
                and data["sha"].lower() == commit_match.group(1).lower()
            )
            if (
                immutable
                and (
                    (existing_immutable and status in {200, 404})
                    or matching_commit
                )
                and len(self._immutable_cache) < 256
            ):
                self._immutable_cache[url] = result
            return result
        raise GuardError(f"GitHub API {method_u} failed: {last_exc}")

    def get_json(self, path: str) -> Any:
        status, data, _ = self.request("GET", path)
        if status == 401 or status == 403:
            raise GuardError(_github_api_denied(status, path, data))
        if status == 404:
            raise GuardError(f"GitHub API not found (404) for {path}")
        if status < 200 or status >= 300:
            raise GuardError(f"GitHub API HTTP {status} for {path}")
        return data

    def get_optional(self, path: str) -> tuple[int, Any]:
        status, data, _ = self.request("GET", path)
        if status in {401, 403}:
            raise GuardError(_github_api_denied(status, path, data))
        return status, data

    def paginate(self, path: str, *, hard_limit: int = MAX_COMMENT_PAGES_ITEMS) -> list[Any]:
        items: list[Any] = []
        next_url: str | None
        if path.startswith("https://"):
            next_url = _ensure_api_url(path)
        else:
            sep = "&" if "?" in path else "?"
            next_url = API_ORIGIN + path + f"{sep}per_page=100"

        visited: set[str] = set()
        while next_url:
            if next_url in visited or len(visited) >= 100:
                raise GuardError("pagination cycle or page bound exceeded")
            visited.add(next_url)
            status, data, headers = self.request("GET", next_url)
            if status in {401, 403}:
                raise GuardError(f"GitHub API denied ({status}) while paginating")
            if status < 200 or status >= 300:
                raise GuardError(f"GitHub API HTTP {status} while paginating")
            if not isinstance(data, list):
                raise GuardError("GitHub API pagination expected a JSON array")
            items.extend(data)
            if len(items) > hard_limit:
                raise GuardError(
                    f"pagination exceeded bound ({hard_limit}); refusing partial accept"
                )
            nxt = _parse_link_next(headers.get("link"))
            if nxt is None:
                break
            next_url = _ensure_api_url(nxt)
        return items

    def iter_pages_newest_first(
        self, path: str, *, hard_limit: int = MAX_COMMENT_PAGES_ITEMS
    ) -> Iterator[Any]:
        """Yield items newest-first without fetching older pages after the caller stops.

        Page 1 is requested to read ``rel=last`` and is cached, not yielded, until
        the reverse walk reaches it. ``rel=prev`` / ``rel=first`` may name that
        same page as ``page=1``; reuse the cache instead of treating that as a cycle.
        Repeating a page already walked this iterator is a cycle.
        """
        if path.startswith("https://"):
            first_url = _ensure_api_url(path)
        else:
            sep = "&" if "?" in path else "?"
            first_url = API_ORIGIN + path + f"{sep}per_page=100"

        visited: set[str] = set()
        # Discovery GET of page 1 may later reappear as rel=prev/first with page=1.
        page_cache: dict[str, tuple[Any, dict[str, str]]] = {}
        # Pages already consumed this walk; distinct from the HTTP cache.
        walked: set[str] = set()
        yielded = 0

        def fetch(url: str) -> tuple[Any, dict[str, str]]:
            cached = page_cache.get(url)
            if cached is None and _same_first_page(url, first_url):
                cached = page_cache.get(first_url)
            if cached is not None:
                return cached
            if url in visited or len(visited) >= 100:
                raise GuardError("pagination cycle or page bound exceeded")
            visited.add(url)
            status, data, headers = self.request("GET", url)
            if status in {401, 403}:
                raise GuardError(f"GitHub API denied ({status}) while paginating")
            if status < 200 or status >= 300:
                raise GuardError(f"GitHub API HTTP {status} while paginating")
            if not isinstance(data, list):
                raise GuardError("GitHub API pagination expected a JSON array")
            page_cache[url] = (data, headers)
            return data, headers

        def walk_key(url: str) -> str:
            ensured = _ensure_api_url(url)
            if _same_first_page(ensured, first_url):
                return first_url
            return ensured

        _, first_headers = fetch(first_url)
        last_raw = _parse_link_rel(first_headers.get("link"), "last")
        next_raw = _parse_link_rel(first_headers.get("link"), "next")
        if next_raw and not last_raw:
            raise GuardError("pagination last relation missing")
        last_url = _ensure_api_url(last_raw) if last_raw else None
        # Do not yield page 1 until the reverse walk reaches it (if ever).
        current: str | None = (
            last_url if last_url is not None and last_url != first_url else first_url
        )

        while current:
            key = walk_key(current)
            if key in walked:
                raise GuardError("pagination cycle or page bound exceeded")
            data, headers = fetch(current)
            walked.add(key)
            for event in reversed(data):
                yielded += 1
                if yielded > hard_limit:
                    raise GuardError(
                        f"pagination exceeded bound ({hard_limit}); refusing partial accept"
                    )
                yield event
            prev_raw = _parse_link_rel(headers.get("link"), "prev")
            if prev_raw is None:
                break
            current = _ensure_api_url(prev_raw)

    def _resolve_bot_login(
        self, expected_login: str, *, expected_id: int | None = None
    ) -> tuple[int, str]:
        """Resolve one bot login to its numeric id and verify that record.

        ``expected_id`` is the official Actions bot's public id. A configured
        app has no fixed id: the login must match and ``type`` must be Bot.
        The accepted result is still exactly one acting id.
        """
        status, data = self.get_optional(
            f"/users/{urllib.parse.quote(expected_login)}"
        )
        user_id = data.get("id") if isinstance(data, dict) else None
        # `bool` subclasses `int`, so `isinstance` would accept a JSON `true`. The app-slug
        # path has no fixed id to cross-check against, so that would become the acting id,
        # and the id must also be positive as on the `/user` path.
        if status == 200 and isinstance(data, dict) and type(user_id) is int and user_id > 0:
            login = data.get("login")
            if expected_id is None:
                if login != expected_login:
                    raise GuardError(
                        "acting app login mismatch: "
                        f"expected {expected_login!r}, got {login!r}"
                    )
                if data.get("type") != "Bot":
                    raise GuardError(
                        "acting app user type must be Bot, "
                        f"got {data.get('type')!r}"
                    )
            elif login != expected_login or data["id"] != expected_id:
                raise GuardError("github-actions[bot] login mismatch")
            self._own_id = int(data["id"])
            self._own_login = expected_login
            return self._own_id, self._own_login
        if expected_id is None:
            raise GuardError(f"cannot resolve acting app bot {expected_login}")
        raise GuardError("cannot resolve official GitHub Actions bot identity")

    def resolve_own_user(self) -> tuple[int, str]:
        if self._own_id is not None and self._own_login is not None:
            return self._own_id, self._own_login
        slug = os.environ.get("A38_ACTOR_APP_SLUG", "").strip()
        if slug and _LOGIN_RE.fullmatch(slug) is None:
            raise GuardError(
                f"A38_ACTOR_APP_SLUG is not a GitHub app slug: {slug!r}"
            )
        status, data, _ = self.request("GET", "/user")
        user_id = data.get("id") if isinstance(data, dict) else None
        # `bool` subclasses `int`, so `isinstance` would accept a JSON `true` here and
        # `True == 1` would make user id 1 the acting user.
        if status == 200 and isinstance(data, dict) and type(user_id) is int and user_id > 0:
            login = data.get("login")
            if not isinstance(login, str) or not login:
                raise GuardError("/user returned no login")
            self._own_id = data["id"]
            self._own_login = login
            return self._own_id, self._own_login
        # Not gated on GITHUB_ACTIONS: the same reconciler runs on a trusted
        # external host outside Actions. A configured app is not the Actions bot.
        if slug and status in {401, 403, 404}:
            return self._resolve_bot_login(f"{slug}[bot]")
        # GitHub Actions GITHUB_TOKEN often cannot call /user.
        if status in {401, 403, 404} and os.environ.get("GITHUB_ACTIONS") == "true":
            return self._resolve_bot_login(
                GITHUB_ACTIONS_BOT_LOGIN,
                expected_id=GITHUB_ACTIONS_BOT_ID,
            )
        raise GuardError(f"cannot resolve acting user (HTTP {status})")


def fetch_pull(api: GitHubApi, repo: str, number: int) -> PullSnapshot:
    repo = _validate_repo(repo)
    data = api.get_json(f"/repos/{repo}/pulls/{number}")
    if not isinstance(data, dict):
        raise GuardError("pull response is not an object")
    head = data.get("head") or {}
    base = data.get("base") or {}
    user = data.get("user") or {}
    if not isinstance(head, dict) or not isinstance(base, dict) or not isinstance(user, dict):
        raise GuardError("pull payload missing head/base/user")
    base_repo = base.get("repo")
    head_repo = head.get("repo")
    # Closed fork PRs retain their head SHA after the fork repository is deleted.
    # No head contents will be read or published for this successful no-op.
    if data.get("state") == "closed" and head_repo is None:
        head_repo = {"full_name": repo}
    if not isinstance(base_repo, dict) or not isinstance(head_repo, dict):
        raise GuardError("pull repositories missing (head repository may have been deleted)")
    if _validate_repo(base_repo.get("full_name")).lower() != repo.lower():
        raise GuardError("pull base repository differs from requested repository")
    head_repository = _validate_repo(head_repo.get("full_name"))
    head_sha = head.get("sha")
    base_sha = base.get("sha")
    base_ref = base.get("ref")
    if not isinstance(head_sha, str) or not isinstance(base_sha, str):
        raise GuardError("pull head/base sha missing")
    base_ref = _validate_base_for_context(base_ref)
    author_id = user.get("id")
    author_login = user.get("login")
    if type(author_id) is not int or author_id <= 0:
        raise GuardError("pull author id must be numeric")
    if not isinstance(author_login, str):
        author_login = ""
    author_type_raw = user.get("type")
    author_type = author_type_raw if isinstance(author_type_raw, str) else ""
    private = base_repo.get("private")
    if type(private) is not bool:
        raise GuardError("pull repository visibility must be a JSON boolean")
    state = data.get("state")
    if state not in {"open", "closed"}:
        raise GuardError("pull state missing")
    # Trusted default branch comes only from the PR base repository metadata.
    # Never use head.repo, PR text, or branch-name heuristics.
    default_branch = _parse_default_branch(
        base_repo.get("default_branch"), required=(state == "open")
    )
    # Fail closed for the draft exemption: only JSON true is draft.
    draft = data.get("draft") is True
    title = data.get("title")
    body = data.get("body")
    if not isinstance(title, str):
        title = ""
    if not isinstance(body, str):
        body = ""
    return PullSnapshot(
        repo=repo,
        number=number,
        state=state,
        head_sha=_validate_sha(head_sha, "head"),
        base_sha=_validate_sha(base_sha, "base"),
        base_ref=base_ref,
        private=private,
        author_id=author_id,
        author_login=author_login,
        author_type=author_type,
        head_repo=head_repository,
        default_branch=default_branch,
        draft=draft,
        title=title,
        body=body,
    )


def fetch_pull_commits(api: GitHubApi, repo: str, number: int) -> list[dict[str, Any]]:
    """Return every commit object on the pull request (data only; never execute).

    GitHub lists at most 250 pull-request commits. Reaching that cap is
    treated as a truncated list: fail closed instead of scanning a prefix.
    """
    repo = _validate_repo(repo)
    items = api.paginate(f"/repos/{repo}/pulls/{number}/commits")
    if len(items) >= PULL_COMMITS_API_CAP:
        raise PullCommitsTruncatedError(
            "pull commit list truncated at GitHub 250-commit cap; refusing partial scan"
        )
    commits: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise GuardError("commit payload is not an object")
        commits.append(item)
    return commits


def _commit_attribution_reasons(
    commit: Mapping[str, Any], patterns: AttributionPatterns
) -> list[str]:
    """Collect tool-attribution reasons from one commits-API payload item."""
    sha_raw = commit.get("sha")
    sha7 = sha_raw[:7] if isinstance(sha_raw, str) and sha_raw else "unknown"
    reasons: list[str] = []
    inner = commit.get("commit")
    inner_dict: Mapping[str, Any] | None
    message = inner.get("message") if isinstance(inner, dict) else None
    if not isinstance(message, str) or not message.strip():
        reasons.append(f"commit {sha7} message missing")
        inner_dict = inner if isinstance(inner, dict) else None
    else:
        reasons.extend(
            find_tool_attribution(
                message, source=f"commit {sha7} message", patterns=patterns
            )
        )
        inner_dict = inner
    if isinstance(inner_dict, Mapping):
        for role in ("author", "committer"):
            person = inner_dict.get(role)
            if isinstance(person, dict):
                name = person.get("name") if isinstance(person.get("name"), str) else ""
                email = person.get("email") if isinstance(person.get("email"), str) else ""
                if name:
                    reasons.extend(
                        find_tool_attribution(
                            name, source=f"commit {sha7} {role}", patterns=patterns
                        )
                    )
                if email:
                    reasons.extend(
                        find_tool_attribution(
                            email, source=f"commit {sha7} {role}", patterns=patterns
                        )
                    )
    for role in ("author", "committer"):
        person = commit.get(role)
        if isinstance(person, dict):
            login = person.get("login")
            if isinstance(login, str):
                reasons.extend(
                    find_tool_attribution(
                        login, source=f"commit {sha7} {role}", patterns=patterns
                    )
                )
    return reasons


def _human_coauthor(text: str, patterns: AttributionPatterns, company: frozenset[str]) -> bool:
    """True when ``text`` has a ``Co-Authored-By`` trailer of a human.

    A human trailer names no configured tool or noreply address and is no
    company account: neither its display name nor the local part of its
    GitHub noreply address (``<id>+<login>@users.noreply.github.com``) is a
    listed login. A bot is never that human (ADR-681): a display name or
    address login ending in ``[bot]`` (the bot user of a GitHub App,
    ``<id>+<slug>[bot]@users.noreply.github.com``) does not count, listed
    or not.
    """
    for match in _COAUTHOR_LINE_RE.finditer(text):
        line = match.group(0)
        if _coauthor_line_is_ai(line, patterns):
            continue
        rest = match.group(1)
        email_m = _TRAILER_EMAIL_RE.search(rest)
        name = (rest[: email_m.start()] if email_m else rest).strip().casefold()
        local = email_m.group(1).split("@", 1)[0].casefold() if email_m else ""
        login = local.split("+", 1)[1] if "+" in local else local
        if name.endswith(BOT_SUFFIX) or login.endswith(BOT_SUFFIX):
            continue
        if name and name not in company and login not in company:
            return True
    return False


def company_commit_reasons(
    commit: Mapping[str, Any], patterns: AttributionPatterns, company: frozenset[str]
) -> list[str]:
    """A commit of a company account without a human co-author (ADR-113).

    ``company`` holds the case-folded logins of ``company_accounts`` in the
    trusted ``.github/pr-guard.json``. A commit whose GitHub author or
    committer login is listed must name the person who gave the instruction
    as ``Co-Authored-By``. Pure: no I/O. Empty when nothing is listed, the
    commit is no company commit, or it names a human co-author.
    """
    if not company:
        return []
    logins = []
    for role in ("author", "committer"):
        person = commit.get(role)
        login = person.get("login") if isinstance(person, dict) else None
        if isinstance(login, str):
            logins.append(login.casefold())
    if not any(login in company for login in logins):
        return []
    inner = commit.get("commit")
    message = inner.get("message") if isinstance(inner, dict) else None
    if isinstance(message, str) and _human_coauthor(message, patterns, company):
        return []
    sha_raw = commit.get("sha")
    sha7 = sha_raw[:7] if isinstance(sha_raw, str) and sha_raw else "unknown"
    return [f"commit {sha7}: company account commit without a human co-author"]


def _parse_default_branch(raw: Any, *, required: bool) -> str:
    """Validate repository default_branch; open PRs fail closed when missing."""
    if isinstance(raw, str) and raw:
        try:
            return _validate_base_for_context(raw)
        except GuardError as exc:
            if required:
                raise GuardError(
                    "pull repository default_branch missing or invalid"
                ) from exc
            return ""
    if required:
        raise GuardError("pull repository default_branch missing or invalid")
    return ""


def _decode_contents_file(data: Mapping[str, Any]) -> bytes:
    encoding = data.get("encoding")
    content = data.get("content")
    if encoding != "base64" or not isinstance(content, str):
        raise GuardError("contents API response missing base64 content")
    if len(content) > 2 * MAX_FILE_BYTES:
        raise GuardError("repository file exceeds size limit")
    try:
        raw = base64.b64decode("".join(content.split()), validate=True)
        if len(raw) > MAX_FILE_BYTES:
            raise GuardError("repository file exceeds size limit")
        return raw
    except (ValueError, TypeError) as exc:
        raise GuardError(f"contents API base64 decode failed: {exc}") from exc


def fetch_file_at_ref(api: GitHubApi, repo: str, path: str, ref: str) -> bytes | None:
    status, data = api.get_optional(
        f"/repos/{repo}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref)}"
    )
    if status == 404:
        return None
    if status < 200 or status >= 300:
        raise GuardError(f"contents HTTP {status} for {path}@{ref}")
    if not isinstance(data, dict):
        raise GuardError("contents response must be a file object")
    if data.get("type") != "file":
        raise GuardError(f"{path} is not a file at {ref}")
    return _decode_contents_file(data)


FINDING_CLASSES_FILE = Path(__file__).resolve().parents[1] / "agent_hub" / "features.json"
"""Where the run reads the switch: the hub's switch file in the guard's own
trusted source tree (the action ``a38-guard`` runs with ``PYTHONPATH`` on the
``src`` of its pinned revision, never the consumer's work tree), so the guard
reads it without a GitHub request and reads a review comment as the hub of
that revision writes it. A tree without the file is off."""
FINDING_CLASSES_ENVIRONMENT = "prd"
"""The environment of the switch file the guard follows: production's."""
_finding_classes: list[bool] = [False]
"""The switch of this run (``main``); off unless the run read it on."""


def finding_classes_in(raw: bytes | None) -> bool:
    """Whether the switch file ``raw`` turns finding_classes on in the
    production environment; anything else, also a file that does not parse,
    is off."""
    if raw is None:
        return False
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    features = data.get("features") if isinstance(data, dict) else None
    entry = features.get("finding_classes") if isinstance(features, dict) else None
    environments = entry.get("environments") if isinstance(entry, dict) else None
    if not isinstance(environments, dict):
        return False
    return environments.get(FINDING_CLASSES_ENVIRONMENT) is True


def finding_classes_of() -> bool:
    """The hub's switch finding_classes of the guard's own source tree
    (``FINDING_CLASSES_FILE``), read from disk, never from GitHub. A file that
    is absent or cannot be read is off: the guard then reads every comment
    exactly as before."""
    try:
        raw = FINDING_CLASSES_FILE.read_bytes()
    except OSError:
        return False
    return finding_classes_in(raw)


def classes_now(classes: bool | None) -> bool:
    """``classes`` as given (the runner passes its hub's switch), else this
    run's (``_finding_classes``)."""
    return _finding_classes[0] if classes is None else classes


def fetch_merge_base(api: GitHubApi, repo: str, base_sha: str, head_sha: str) -> str | None:
    """Merge-base commit of the exact base and head SHAs, or None when GitHub has none."""
    if base_sha == head_sha:
        return base_sha
    status, data = api.get_optional(
        f"/repos/{repo}/compare/{base_sha}...{head_sha}?per_page=1"
    )
    if status in {404, 422}:
        return None
    if status < 200 or status >= 300:
        raise GuardError(f"compare HTTP {status} for {base_sha}...{head_sha}")
    merge_base = data.get("merge_base_commit") if isinstance(data, dict) else None
    sha = merge_base.get("sha") if isinstance(merge_base, dict) else None
    if not isinstance(sha, str) or HEAD_SHA_RE.fullmatch(sha) is None:
        raise GuardError("compare response missing a valid merge_base_commit sha")
    return sha


def fetch_policy_text(api: GitHubApi, repo: str, base_sha: str) -> str | None:
    raw = fetch_file_at_ref(api, repo, POLICY_PATH, base_sha)
    if raw is None:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GuardError(f"{POLICY_PATH} is not valid UTF-8: {exc}") from exc


def resolve_default_branch_commit(api: GitHubApi, repo: str, default_branch: str) -> str:
    """Resolve the trusted default branch name to an immutable lowercase commit SHA.

    Uses live PR ``base.repo.default_branch`` metadata only to locate configuration.
    The branch name itself never decides A38 scope.
    """
    branch = _validate_base_for_context(default_branch)
    path = (
        f"/repos/{repo}/commits/"
        f"{urllib.parse.quote(branch, safe='')}"
    )
    data = api.get_json(path)
    if not isinstance(data, dict):
        raise GuardError("default-branch commit response is not an object")
    sha = data.get("sha")
    return _validate_sha(sha if isinstance(sha, str) else "", "default-branch commit")


def resolve_trusted_guard_config(
    api: GitHubApi, snap: PullSnapshot
) -> TrustedGuardConfig:
    """Load and evaluate `.github/pr-guard.json` from the trusted default revision.

    Always reads the base repository. PR-head configuration can never self-exempt.
    A missing file retains legacy enforce-all for every in-scope target.
    Exact `main` stays out of scope when it is not the repository default branch.
    API denial, non-404 errors and malformed JSON fail closed.
    """
    if not snap.default_branch:
        raise GuardError("pull repository default_branch missing or invalid")
    revision = resolve_default_branch_commit(api, snap.repo, snap.default_branch)
    raw = fetch_file_at_ref(api, snap.repo, PR_GUARD_CONFIG_PATH, revision)
    if raw is None:
        decision, reason = evaluate_a38_scope(
            None, snap.base_ref, default_branch=snap.default_branch
        )
        return TrustedGuardConfig(
            trusted_default_branch=snap.default_branch,
            config_revision=revision,
            config=None,
            raw_bytes=None,
            decision=decision,
            reason=reason,
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GuardError(
            f"maintainer config error: {PR_GUARD_CONFIG_PATH} is not valid UTF-8: {exc}"
        ) from exc
    try:
        config = load_pr_guard_config(text)
        decision, reason = evaluate_a38_scope(
            config, snap.base_ref, default_branch=snap.default_branch
        )
    except PrGuardConfigError as exc:
        raise GuardError(
            f"maintainer config error: invalid {PR_GUARD_CONFIG_PATH} on "
            f"trusted revision {revision}: {exc}"
        ) from exc
    return TrustedGuardConfig(
        trusted_default_branch=snap.default_branch,
        config_revision=revision,
        config=config,
        raw_bytes=raw,
        decision=decision,
        reason=reason,
    )


def check_pr_guard_config_migration(
    api: GitHubApi,
    snap: PullSnapshot,
    *,
    allow_changes: bool,
    merge_base_sha: str | None = None,
) -> list[str]:
    """Require migration approval when `.github/pr-guard.json` bytes change.

    Proposed head configuration is never activated for this PR, even after
    approval; approval only permits the bytes to differ until merge. When the
    head file exists, UTF-8 and strict ``load_pr_guard_config`` schema are
    validated before approval can clear the gate, so a malformed proposal
    cannot merge and break later trusted-config reads. A missing head file
    (removal) remains governed only by exact approval.

    A change counts only when the pull request itself makes it: when the head
    bytes equal the merge-base bytes, the file is untouched and returns early.

    Head bytes are read through the base/target repository at the exact
    validated head SHA so private-fork heads remain reachable with a
    repository-scoped token.
    """
    head_bytes = fetch_file_at_ref(api, snap.repo, PR_GUARD_CONFIG_PATH, snap.head_sha)
    base_bytes = fetch_file_at_ref(api, snap.repo, PR_GUARD_CONFIG_PATH, snap.base_sha)
    if head_bytes == base_bytes:
        return []
    if merge_base_sha is not None and merge_base_sha != snap.base_sha:
        merge_base_bytes = fetch_file_at_ref(
            api, snap.repo, PR_GUARD_CONFIG_PATH, merge_base_sha
        )
        if merge_base_bytes == head_bytes:
            return []
    if head_bytes is not None:
        try:
            text = head_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            return [
                f"{PR_GUARD_CONFIG_PATH} proposed at head is not valid UTF-8: {exc}"
            ]
        try:
            load_pr_guard_config(text)
        except PrGuardConfigError as exc:
            return [
                f"{PR_GUARD_CONFIG_PATH} proposed at head is invalid: {exc}"
            ]
    if allow_changes:
        return []
    return [
        f"{PR_GUARD_CONFIG_PATH} bytes changed vs base; "
        "a maintainer must approve the current head"
    ]


_BLOB_CACHE_LIMIT = 256
_blob_cache: dict[str, bytes] = {}


def _git_tree_entries(data: Any) -> list[Any]:
    if not isinstance(data, dict):
        raise GuardError("git tree response is not an object")
    if data.get("truncated"):
        raise GuardError("git tree response is truncated; refuse partial workflow list")
    tree = data.get("tree")
    if not isinstance(tree, list):
        raise GuardError("git tree missing tree array")
    return tree


def _file_blob_sha(entry: Mapping[str, Any], path: str) -> str | None:
    sha = entry.get("sha")
    if sha is None or sha == "":
        return None
    if isinstance(sha, str) and HEAD_SHA_RE.fullmatch(sha) is not None:
        return sha
    raise GuardError(f"git blob sha is invalid for {path}")


def _required_tree_sha(entry: Mapping[str, Any], path: str) -> str:
    sha = entry.get("sha")
    if not isinstance(sha, str) or HEAD_SHA_RE.fullmatch(sha) is None:
        raise GuardError(f"git tree entry {path!r} missing a valid 40- or 64-character sha")
    return sha


def _named_tree_entry(tree: list[Any], name: str) -> dict[str, Any] | None:
    for entry in tree:
        if not isinstance(entry, dict):
            continue
        if entry.get("path") == name and entry.get("type") == "tree":
            return entry
    return None


def _fetch_git_blob(api: GitHubApi, repo: str, sha: str) -> bytes:
    cached = _blob_cache.get(sha)
    if cached is not None:
        return cached
    data = api.get_json(f"/repos/{repo}/git/blobs/{sha}")
    if not isinstance(data, dict):
        raise GuardError("git blob response is not an object")
    returned = data.get("sha")
    if not isinstance(returned, str) or returned.lower() != sha.lower():
        raise GuardError(f"git blob sha mismatch for {sha}")
    raw = _decode_contents_file(data)
    if len(_blob_cache) < _BLOB_CACHE_LIMIT:
        _blob_cache[sha] = raw
    return raw


def _prefetch_git_blobs(api: GitHubApi, repo: str, shas: set[str]) -> None:
    if not shas or repo.count("/") != 1:
        return
    owner, name = repo.split("/", 1)
    ordered = sorted(shas)
    for offset in range(0, len(ordered), 50):
        chunk = ordered[offset : offset + 50]
        declarations = ["$owner: String!", "$name: String!"]
        fields: list[str] = []
        variables = {"owner": owner, "name": name}
        for index, sha in enumerate(chunk):
            variable = f"oid{index}"
            declarations.append(f"${variable}: GitObjectID!")
            fields.append(
                f"b{index}: object(oid: ${variable}) {{ "
                "... on Blob { oid text isBinary isTruncated } }"
            )
            variables[variable] = sha
        query = (
            f"query({', '.join(declarations)}) {{ "
            "repository(owner: $owner, name: $name) { "
            f"{' '.join(fields)}"
            " } }"
        )
        try:
            status, data, _headers = api.request(
                "POST",
                "/graphql",
                body={"query": query, "variables": variables},
                retry=False,
            )
        except Exception as exc:
            if is_rate_limit_error(exc) and api._rate_limit is not None:
                raise
            return
        if status != 200 or not isinstance(data, Mapping):
            return
        root = data.get("data")
        repository = root.get("repository") if isinstance(root, Mapping) else None
        for index, sha in enumerate(chunk):
            blob = repository.get(f"b{index}") if isinstance(repository, Mapping) else None
            if not isinstance(blob, Mapping):
                continue
            oid = blob.get("oid")
            text = blob.get("text")
            if (
                not isinstance(oid, str)
                or oid.lower() != sha.lower()
                or blob.get("isBinary") is not False
                or blob.get("isTruncated") is not False
                or not isinstance(text, str)
            ):
                continue
            try:
                raw = text.encode("utf-8")
            except UnicodeEncodeError:
                continue
            if len(raw) > MAX_FILE_BYTES:
                continue
            digest = object_ids.blob_id(raw, sha.lower())
            if digest != sha.lower():
                continue
            if len(_blob_cache) < _BLOB_CACHE_LIMIT:
                _blob_cache[sha] = raw


def _workflow_file_bytes(
    api: GitHubApi,
    repo: str,
    path: str,
    commit_sha: str,
    inventory: Mapping[str, str | None],
) -> bytes | None:
    if path not in inventory:
        return None
    blob_sha = inventory[path]
    if blob_sha is None:
        raw = fetch_file_at_ref(api, repo, path, commit_sha)
        if raw is None:
            raise GuardError(
                f"{path} is listed in the git tree at {commit_sha} but is not readable"
            )
        return raw
    return _fetch_git_blob(api, repo, blob_sha)


def workflow_blobs_at(api: GitHubApi, repo: str, sha: str) -> dict[str, str | None]:
    data = api.get_json(f"/repos/{repo}/git/trees/{sha}")
    tree = _git_tree_entries(data)
    found: dict[str, str | None] = {}
    has_flat = False
    for entry in tree:
        if not isinstance(entry, dict):
            continue
        if entry.get("type") != "blob":
            continue
        path = entry.get("path")
        if not isinstance(path, str) or WORKFLOW_FILE_RE.match(path) is None:
            continue
        has_flat = True
        found[path] = _file_blob_sha(entry, path)
    if has_flat:
        return found

    github_entry = _named_tree_entry(tree, ".github")
    if github_entry is None:
        return {}
    github_sha = _required_tree_sha(github_entry, ".github")
    github_tree = _git_tree_entries(
        api.get_json(f"/repos/{repo}/git/trees/{github_sha}")
    )
    workflows_entry = _named_tree_entry(github_tree, "workflows")
    if workflows_entry is None:
        return {}
    workflows_sha = _required_tree_sha(workflows_entry, "workflows")
    workflows_tree = _git_tree_entries(
        api.get_json(f"/repos/{repo}/git/trees/{workflows_sha}")
    )
    result: dict[str, str | None] = {}
    for entry in workflows_tree:
        if not isinstance(entry, dict):
            continue
        if entry.get("type") != "blob":
            continue
        name = entry.get("path")
        if not isinstance(name, str):
            continue
        path = ".github/workflows/" + name
        if WORKFLOW_FILE_RE.match(path) is None:
            continue
        result[path] = _file_blob_sha(entry, path)
    return result


def list_workflow_paths(api: GitHubApi, repo: str, sha: str) -> list[str]:
    return sorted(workflow_blobs_at(api, repo, sha).keys())


def _load_yaml(text: str) -> Any:
    """Safe YAML only; duplicate keys, excessive nesting and aliases fail closed."""
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError as exc:
        raise GuardError("PyYAML is required to validate workflow inventory") from exc

    class StrictLoader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise GuardError("workflow YAML aliases are not supported")
            self.a38_depth = getattr(self, "a38_depth", 0) + 1
            if self.a38_depth > 64:
                raise GuardError("workflow YAML nesting exceeds limit")
            try:
                return super().compose_node(parent, index)
            finally:
                self.a38_depth -= 1

        def construct_mapping(self, node, deep=False):
            keys = set()
            for key_node, _ in node.value:
                key = self.construct_object(key_node, deep=deep)
                if not isinstance(key, (str, int, float, bool, type(None))):
                    raise GuardError("workflow YAML mapping key must be scalar")
                if key in keys:
                    raise GuardError("workflow YAML has duplicate mapping keys")
                keys.add(key)
            return super().construct_mapping(node, deep=deep)

    try:
        return yaml.load(text, Loader=StrictLoader)
    except Exception as exc:  # noqa: BLE001 — surface YAML errors loudly
        raise GuardError(f"workflow YAML safe_load failed: {exc}") from exc


def enumerate_workflow_jobs(workflow_path: str, content: bytes) -> list[str]:
    if len(content) > MAX_FILE_BYTES:
        raise GuardError("workflow exceeds size limit")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GuardError(f"{workflow_path} is not UTF-8: {exc}") from exc
    loaded = _load_yaml(text)
    if not isinstance(loaded, dict):
        raise GuardError(f"{workflow_path} top level must be a mapping")
    jobs = loaded.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        raise GuardError(f"{workflow_path} jobs must be a mapping")
    out: list[str] = []
    for key in jobs:
        if not isinstance(key, str) or not key:
            raise GuardError(f"{workflow_path} has a non-string job id")
        out.append(key)
    return out


def classified_pairs(policy: Mapping[str, Any]) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for job in policy.get("jobs") or []:
        if not isinstance(job, Mapping):
            continue
        pairs.add((str(job["workflow"]), str(job["job"])))
    for exc in policy.get("exclusions") or []:
        if not isinstance(exc, Mapping):
            continue
        pairs.add((str(exc["workflow"]), str(exc["job"])))
    return pairs


def check_workflows_against_policy(
    api: GitHubApi,
    repo: str,
    *,
    head_sha: str,
    base_sha: str,
    policy: Mapping[str, Any],
    allow_changes: bool = False,
    merge_base_sha: str | None = None,
) -> list[str]:
    """Return maintainer-facing problems for head workflows vs trusted base policy.

    Head workflow trees and blobs are always read through ``repo`` (the PR base
    / target repository) at the exact validated head SHA. Repository-scoped
    tokens cannot list private fork trees; the PR head commit is reachable via
    the base repository Git object network. Never substitute merge refs or
    treat fork 404 as success.
    """
    problems: list[str] = []
    # Inventory failures are operational errors, including in observe mode.
    # Only an inventory successfully fetched and assessed can be advisory.
    head_map = workflow_blobs_at(api, repo, head_sha)
    base_map = workflow_blobs_at(api, repo, base_sha)
    _prefetch_git_blobs(
        api,
        repo,
        {
            sha
            for sha in (*head_map.values(), *base_map.values())
            if isinstance(sha, str) and sha not in _blob_cache
        },
    )

    allowed = classified_pairs(policy)
    actual: set[tuple[str, str]] = set()
    all_paths = sorted(set(head_map) | set(base_map))
    merge_base_map: Mapping[str, str | None] | None = None
    for path in all_paths:
        head_blob = head_map[path] if path in head_map else None
        base_blob = base_map[path] if path in base_map else None
        if (
            path in head_map
            and path in base_map
            and isinstance(head_blob, str)
            and head_blob == base_blob
        ):
            shared = _fetch_git_blob(api, repo, head_blob)
            head_bytes = shared
            base_bytes = shared
        else:
            head_bytes = _workflow_file_bytes(api, repo, path, head_sha, head_map)
            base_bytes = _workflow_file_bytes(api, repo, path, base_sha, base_map)
        if head_bytes != base_bytes and not allow_changes:
            if merge_base_sha is not None and merge_base_sha != base_sha:
                if merge_base_map is None:
                    merge_base_map = workflow_blobs_at(api, repo, merge_base_sha)
                    _prefetch_git_blobs(
                        api,
                        repo,
                        {
                            sha
                            for sha in merge_base_map.values()
                            if isinstance(sha, str) and sha not in _blob_cache
                        },
                    )
                merge_base_bytes = _workflow_file_bytes(
                    api, repo, path, merge_base_sha, merge_base_map
                )
                changed_by_pull_request = head_bytes != merge_base_bytes
            else:
                changed_by_pull_request = True
            if changed_by_pull_request:
                problems.append(
                    f"{path} bytes changed vs base; "
                    "a maintainer must approve the current head"
                )
        if head_bytes is None:
            # Removed at head: still fine for classification; no head jobs to require.
            continue
        try:
            job_ids = enumerate_workflow_jobs(path, head_bytes)
        except GuardError as exc:
            problems.append(str(exc))
            continue
        for job_id in job_ids:
            actual.add((path, job_id))
            if (path, job_id) not in allowed:
                problems.append(
                    f"unclassified workflow job {path!r} / {job_id!r}; "
                    "add it to jobs or exclusions in .github/a38.json on the base"
                )
    if allowed - actual:
        problems.append("policy classifies workflow jobs absent from the current head")
    # Matrix: we classify the job id only; do not invent variant counts.
    return problems


def blob_url(repo: str, sha: str, path: str) -> str:
    return f"https://github.com/{repo}/blob/{sha}/{path}"


def build_run_instructions(base_sha: str) -> str:
    return (
        "python -m agent_cli.a38 run --repo . --policy /tmp/a38-policy.json "
        f"--base-sha {base_sha} --output /tmp/a38-report.md --logs-dir /tmp/a38-logs"
    )


def _report_accepted(assessment: Assessment) -> bool:
    """True when a verified author report is the pass evidence (not only a write waiver)."""
    return assessment.report_status == "pass"


def _docs_report_waiver(reason: str) -> bool:
    return reason in {"markdown-only change set", "guard-docs change set"}


PUBLIC_WAIVER = "public repository"
"""Author-report waiver of a public target whose trusted pr-guard.json sets `public_ci_on_github` (ADR-552): its tests
and checks run on GitHub Actions, which stay required; an A38 local CI report would repeat them in a test VM. Like the
docs waivers it never holds Ready through red CI, and it never releases a deployment environment."""


def still_waived(reason: str, pull: PullSnapshot) -> bool:
    """True when a waiver that does not depend on the author's rights still holds for the re-fetched `pull`: a public
    target for `PUBLIC_WAIVER`. The docs waivers re-read the file inventory themselves."""
    return reason == PUBLIC_WAIVER and pull.private is False


def _draft_docs_waiver_pass(assessment: Assessment) -> bool:
    """True when a draft independently confirmed docs-report waiver pass (markdown-only and guard-docs)."""
    return (
        assessment.draft
        and not assessment.hard_fail
        and assessment.write_ready
        and _docs_report_waiver(assessment.write_ready_reason)
        and assessment.review_ok
        and assessment.status == "pass"
    )


def _steps_url(url: str) -> str:
    """Draft greeting target: the author steps, not the contract title."""
    base = url or "docs/a38.md"
    if "#" in base.split("?", 1)[0]:
        return base
    return base + "#what-you-must-do"


def _approval_split(reasons: Sequence[str]) -> tuple[list[str], list[str]]:
    paths: list[str] = []
    others: list[str] = []
    for reason in reasons:
        if reason.endswith(_APPROVAL_SUFFIX):
            path = reason[: -len(_APPROVAL_SUFFIX)].strip()
            if path and path not in paths:
                paths.append(path)
        else:
            others.append(reason)
    return paths, others


def _hard_fail_texts(assessment: Assessment) -> tuple[str, str]:
    """The EN/DE sentences naming the hard-fail cause. Both empty when not a hard fail."""
    missing_msg = any("message missing" in r for r in assessment.reasons)
    attr_hit = any(
        "AI co-author" in r
        or "AI session" in r
        or "generated-with" in r
        or "AI author identity" in r
        for r in assessment.reasons
    )
    patterns_problem = any(
        r.startswith(_ATTRIBUTION_PATTERNS_REASON) for r in assessment.reasons
    )
    if assessment.hard_fail and patterns_problem:
        hard_fail_en = (
            "dfx pr guard cannot scan for tool-attribution because its attribution "
            "patterns are missing or invalid. A maintainer sets the Actions variable "
            "A38_ATTRIBUTION_PATTERNS for the guard input attribution_patterns, as the "
            "guard docs describe under Attribution patterns."
        )
        hard_fail_de = (
            "dfx pr guard kann nicht auf Tool-Attribution prüfen, weil die "
            "Attribution-Muster fehlen oder ungültig sind. Ein Maintainer setzt die "
            "Actions-Variable A38_ATTRIBUTION_PATTERNS für den Guard-Input "
            "attribution_patterns, wie die Guard-Doku unter Attribution patterns beschreibt."
        )
    elif assessment.hard_fail and missing_msg and attr_hit:
        hard_fail_en = (
            "Tool-attribution or an unscannable commit message fails dfx pr guard. "
            "Remove those attribution markers or supply a non-empty commit message."
        )
        hard_fail_de = (
            "Tool-Attribution oder eine nicht lesbare Commit-Message lässt dfx pr guard "
            "fehlschlagen. Attribution-Marker entfernen oder eine nicht-leere Commit-Message liefern."
        )
    elif assessment.hard_fail and missing_msg:
        hard_fail_en = (
            "An unscannable or empty commit message fails dfx pr guard. "
            "Supply a non-empty commit message."
        )
        hard_fail_de = (
            "Eine nicht lesbare oder leere Commit-Message lässt dfx pr guard fehlschlagen. "
            "Eine nicht-leere Commit-Message liefern."
        )
    elif assessment.hard_fail:
        hard_fail_en = (
            "Tool-attribution in the PR title, PR body, or a commit fails dfx pr guard. "
            "Remove those attribution markers."
        )
        hard_fail_de = (
            "Tool-Attribution in PR-Titel, PR-Body oder einem Commit lässt dfx pr guard "
            "fehlschlagen. Diese Attribution-Marker müssen entfernt werden."
        )
    else:
        hard_fail_en = ""
        hard_fail_de = ""
    return hard_fail_en, hard_fail_de


def build_approval_comment(assessment: Assessment) -> str | None:
    """Separate comment when changed bytes still need approval.

    The welcome comment stays. This one is absent when nothing needs that
    approval, including on a pull request that is not a draft. A docs-waiver
    draft keeps the welcome and does not get this extra posting.
    """
    if _draft_docs_waiver_pass(assessment):
        return None
    paths, others = _approval_split(assessment.reasons)
    if not paths:
        return None
    hard_fail_en, hard_fail_de = _hard_fail_texts(assessment)
    details = ""
    for path in paths:
        details += f"- Changed paths: `{path}`\n"
    if hard_fail_en:
        details += f"- {hard_fail_en}\n"
        details += (
            "- An ordinary approving review on the current head is still required, "
            "but it does not let the guard continue on its own while the problem "
            "above stands. No special review text is required. The reviewer needs "
            "write, maintain, or admin and must not be the author.\n"
        )
    else:
        details += (
            "- An ordinary approving review on the current head is enough. "
            "No special review text is required. The reviewer needs write, "
            "maintain, or admin and must not be the author.\n"
        )
    for path in paths:
        details += f"- Geänderte Pfade: `{path}`\n"
    if hard_fail_en:
        details += f"- {hard_fail_de}\n"
        details += (
            "- Eine gewöhnliche freigebende Review auf dem aktuellen Head ist "
            "weiterhin nötig, reicht aber allein nicht, solange das Problem "
            "darüber besteht. Kein besonderer Review-Text. Die Person braucht "
            "Schreib-, Maintain- oder Admin-Recht und darf nicht der Autor sein.\n"
        )
    else:
        details += (
            "- Eine gewöhnliche freigebende Review auf dem aktuellen Head reicht. "
            "Kein besonderer Review-Text. Die Person braucht Schreib-, Maintain- "
            "oder Admin-Recht und darf nicht der Autor sein.\n"
        )
    if others:
        details += "- Other problems: " + "; ".join(others) + "\n"
    if hard_fail_en:
        en_sentence = (
            "This pull request needs an approval on the current head from someone "
            "with write, maintain, or admin who is not the author, and that "
            "approval alone does not let the guard continue."
        )
        de_sentence = (
            "Dieser Pull Request braucht auf dem aktuellen Head eine Freigabe von "
            "jemand mit Schreib-, Maintain- oder Admin-Recht, der nicht der Autor "
            "ist, und diese Freigabe allein genügt dem Guard nicht, um die Arbeit "
            "fortzusetzen."
        )
    else:
        en_sentence = (
            "This pull request needs an approval on the current head from someone "
            "with write, maintain, or admin who is not the author, so the guard "
            "can continue."
        )
        de_sentence = (
            "Dieser Pull Request braucht auf dem aktuellen Head eine Freigabe von "
            "jemand mit Schreib-, Maintain- oder Admin-Recht, der nicht der Autor "
            "ist, damit der Guard die Arbeit fortsetzen kann."
        )
    body = (
        f"{APPROVAL_MARKER}\n\n"
        "EN:\n"
        "Approval required\n"
        f"{en_sentence}\n\n"
        "DE:\n"
        "Freigabe nötig\n"
        f"{de_sentence}\n\n"
        f"<details>\n<summary>Details</summary>\n\n{details}\n</details>\n"
    )
    if len(body) > MAX_COMMENT_BODY:
        body = body[: MAX_COMMENT_BODY - 1] + "…\n"
    return body


def build_comment_body(assessment: Assessment) -> str:
    # Every open draft gets the short greeting, including a docs waiver.
    # The waiver comment is only for a pull request that is not a draft.
    if assessment.draft:
        url = _steps_url(assessment.standard_url)
        return (
            f"{GUARD_MARKER}\n\n"
            "EN:\n"
            "Draft instructions\n"
            f"Please follow the steps in the [A38 quality rules]({url}) and leave this pull request in draft.\n\n"
            "DE:\n"
            "Entwurf-Hinweise\n"
            f"Bitte folge den Schritten in den [A38-Qualitätsregeln]({url}) und lass diesen Pull Request im Draft.\n"
        )
    names = ", ".join(assessment.required_names) if assessment.required_names else "(none)"
    problems = "; ".join(assessment.reasons) if assessment.reasons else "none"
    if len(problems) > 800:
        problems = problems[:799] + "…"
    waiver_report = assessment.write_ready and not _report_accepted(assessment)
    hard_fail_en, hard_fail_de = _hard_fail_texts(assessment)
    if _report_accepted(assessment):
        en_tail = "author local-CI report accepted for this head."
        de_tail = "Autor-Local-CI-Report für diesen Head akzeptiert."
    elif waiver_report:
        if assessment.write_ready_reason == "author has write":
            en_tail = (
                "author local-CI report not required because the author "
                "has write on this repository."
            )
            de_tail = (
                "Autor-Local-CI-Report nicht erforderlich, weil der Autor "
                "Write auf diesem Repository hat."
            )
        elif assessment.write_ready_reason == "markdown-only change set":
            en_tail = (
                "author local-CI report not required because every changed "
                "path is a markdown file."
            )
            de_tail = (
                "Autor-Local-CI-Report nicht erforderlich, weil jede "
                "geänderte Datei eine Markdown-Datei ist."
            )
        elif assessment.write_ready_reason == "guard-docs change set":
            en_tail = (
                "author local-CI report not required because the change set is "
                "markdown files and/or .github/workflows/a38-guard.yml."
            )
            de_tail = (
                "Autor-Local-CI-Report nicht erforderlich, weil der Diff nur "
                "Markdown und/oder .github/workflows/a38-guard.yml ist."
            )
        elif assessment.write_ready_reason == PUBLIC_WAIVER:
            en_tail = (
                "author local-CI report not required because the repository is "
                "public; its GitHub checks are the evidence and stay required."
            )
            de_tail = (
                "Autor-Local-CI-Report nicht erforderlich, weil das Repository "
                "öffentlich ist; seine GitHub-Prüfungen sind der Nachweis und "
                "bleiben Pflicht."
            )
        else:
            en_tail = (
                "author local-CI report not required because a write "
                "collaborator marked Ready."
            )
            de_tail = (
                "Autor-Local-CI-Report nicht erforderlich, weil ein "
                "Write-Collaborator Ready gesetzt hat."
            )
    else:
        en_tail = "author local-CI report missing or invalid for this head."
        de_tail = "Autor-Local-CI-Report für diesen Head fehlt oder ist ungültig."
    en = (
        (hard_fail_en + " " if hard_fail_en else "")
        + f"A38 {assessment.status}: "
        + en_tail
    )
    de = (
        (hard_fail_de + " " if hard_fail_de else "")
        + f"A38 {assessment.status}: "
        + de_tail
    )
    if assessment.mode == "observe":
        en = "Observe mode (advisory, not branch-required). " + en
        de = "Observe-Modus (Hinweis, nicht branch-pflichtig). " + de
    run_cmd = build_run_instructions(assessment.base_sha or "BASE_SHA")
    run_cmd += f" --repository {assessment.repo}"
    details = (
        f"- A38 standard: {assessment.standard_url or POLICY_DOCS}\n"
        f"- Active policy: {assessment.policy_url or POLICY_PATH}\n"
        f"- Base: `{assessment.base_sha}`; policy revision: `{assessment.policy_sha or assessment.base_sha}`.\n"
        "- Save the active revision of `.github/a38.json` as `/tmp/a38-policy.json` before running.\n"
        f"- Guard docs: {assessment.guard_docs_url or GUARD_DOCS}\n"
        f"- Required jobs: {names}\n"
        f"- Problems: {problems}\n"
        "- For a workflow or policy change, another maintainer must approve "
        "this pull request on the current head. No special review text is required.\n"
        f"- Run (outside the repo output paths): `{run_cmd}`\n"
        + (
            (
                "- Publish: an author local-CI report is optional for this markdown-only waiver; "
                "if posted, use the PR author's account and preserve the report block.\n"
                if assessment.write_ready_reason == "markdown-only change set"
                else
                "- Publish: an author local-CI report is optional for this guard-docs waiver; "
                "if posted, use the PR author's account and preserve the report block.\n"
                if assessment.write_ready_reason == "guard-docs change set"
                else
                "- Publish: no author local-CI report for a public repository; its tests run on "
                "GitHub Actions and those checks must pass on this head.\n"
                if assessment.write_ready_reason == PUBLIC_WAIVER
                else
                "- Publish: an author local-CI report is optional for this write-collaborator waiver; "
                "if posted, use the PR author's account and preserve the report block.\n"
            )
            if waiver_report
            else
            "- Publish: post the complete generated report as a pull-request comment "
            "using the PR author's account, preserving its report block.\n"
        )
    )
    if assessment.mode == "observe":
        en_title = "A38 observe"
        de_title = "A38 Hinweis"
    else:
        titles = {
            "pass": ("A38 pass", "A38 bestanden"),
            "fail": ("A38 fail", "A38 nicht bestanden"),
            "invalid_policy": ("A38 invalid policy", "A38 ungültige Policy"),
            "not_configured": ("A38 not configured", "A38 nicht konfiguriert"),
            "not_applicable": ("A38 not applicable", "A38 nicht anwendbar"),
        }
        if assessment.status in titles:
            en_title, de_title = titles[assessment.status]
        else:
            en_title = f"A38 {assessment.status}"
            de_title = f"A38 {assessment.status}"
    body = (
        f"{GUARD_MARKER}\n"
        "dfx pr guard\n\n"
        f"EN:\n{en_title}\nThanks for your contribution! This repository follows A38. {en}\n\n"
        f"DE:\n{de_title}\nDanke für deinen Beitrag! In diesem Repository gilt A38. {de}\n\n"
        f"<details>\n<summary>Details</summary>\n\n{details}\n</details>\n"
    )
    if len(body) > MAX_COMMENT_BODY:
        body = body[: MAX_COMMENT_BODY - 1] + "…\n"
    return body


def _status_bits(assessment: Assessment) -> None:
    base = assessment.base_ref
    if assessment.mode == "observe":
        assessment.observe_context = status_context_observe(base)
        assessment.context = ""
        # Observe never claims blocking success on the enforce context.
        assessment.state_for_status = "success"
        if assessment.ok and assessment.status == "pass":
            assessment.description = truncate_desc(
                f"advisory pass for {assessment.head_sha[:7]} (observe)"
            )
        else:
            assessment.description = truncate_desc(
                f"advisory: {assessment.status}; see PR comment (observe)"
            )
        return
    assessment.context = status_context_enforce(base)
    assessment.observe_context = ""
    if assessment.hard_fail:
        # Rule violations must be red CI on the PR head, including drafts and
        # after Ready→draft on the same SHA (leftover clear keys on this prefix).
        assessment.state_for_status = "failure"
        reason = assessment.reasons[0] if assessment.reasons else assessment.status
        assessment.description = truncate_desc(f"hard_fail: {reason}")
        return
    if assessment.draft:
        if _draft_docs_waiver_pass(assessment):
            assessment.state_for_status = "success"
            assessment.description = truncate_desc(
                f"pass: {assessment.write_ready_reason}; A38 report not required"
            )
            return
        # Draft without hard_fail: keep context for audit JSON; do not post
        # success or failure (missing author report must not red-CI a draft).
        assessment.state_for_status = ""
        assessment.description = truncate_desc(
            "draft: A38 status omitted until Ready"
        )
        return
    if assessment.ok and assessment.status == "pass":
        assessment.state_for_status = "success"
        if assessment.write_ready and not _report_accepted(assessment):
            if assessment.write_ready_reason == "author has write":
                assessment.description = truncate_desc(
                    "pass: author has write; A38 report not required"
                )
            elif _docs_report_waiver(assessment.write_ready_reason):
                assessment.description = truncate_desc(
                    f"pass: {assessment.write_ready_reason}; A38 report not required"
                )
            elif assessment.write_ready_reason == PUBLIC_WAIVER:
                assessment.description = truncate_desc(
                    "pass: public repository; GitHub checks are the evidence"
                )
            else:
                assessment.description = truncate_desc(
                    "pass: ready by write collaborator; A38 report not required"
                )
        else:
            assessment.description = truncate_desc(f"pass for {assessment.head_sha[:7]}")
    else:
        assessment.state_for_status = "failure"
        reason = assessment.reasons[0] if assessment.reasons else assessment.status
        assessment.description = truncate_desc(f"{assessment.status}: {reason}")


def _apply_review_result(
    assessment: Assessment, review_ok: bool, review_reasons: Sequence[str]
) -> None:
    """Record the review gate. Enforce fails closed; observe only keeps the draft greeting."""
    assessment.review_ok = review_ok
    assessment.review_reasons = list(review_reasons)
    if assessment.mode == "enforce" and not review_ok:
        assessment.ok = False
        assessment.status = "fail"
        merged: list[str] = []
        for reason in list(review_reasons) + list(assessment.reasons):
            if reason not in merged:
                merged.append(reason)
        assessment.reasons = merged
        _status_bits(assessment)
        # Prefix after _status_bits: that helper runs before the review gate
        # and must not relabel a real A38 failure.
        if not assessment.hard_fail and not assessment.draft:
            reason = (
                review_reasons[0] if review_reasons else "review completion missing"
            )
            assessment.description = truncate_desc(f"review_fail: {reason}")
        assessment.comment_body = build_comment_body(assessment)
    elif assessment.draft and not review_ok:
        # Observe stays pass and does not draft. A missing declaration still
        # keeps the short greeting, including a docs-waiver draft.
        assessment.comment_body = build_comment_body(assessment)
    elif assessment.draft and review_ok:
        # The first comment and status bits are built before this gate, while
        # review_ok is still false. Rebuild once the declaration is valid.
        _status_bits(assessment)
        assessment.comment_body = build_comment_body(assessment)


def _apply_review_record(
    assessment: Assessment, record: Mapping[str, Any]
) -> None:
    """Copy the review heads the gate selected onto the assessment."""
    for attr, key in (
        ("review_first_head", "first_head"),
        ("review_first_created_at", "first_created_at"),
        ("review_second_head", "second_head"),
    ):
        value = record.get(key)
        setattr(assessment, attr, value if isinstance(value, str) else "")


def _apply_write_ready_pass(assessment: Assessment) -> None:
    """Author-report gate only: policy/workflow failures must not call this."""
    assessment.ok = True
    assessment.status = "pass"
    assessment.reasons = []
    _status_bits(assessment)
    assessment.comment_body = build_comment_body(assessment)


def _report_body_outcome(
    body: str,
    *,
    pull: PullSnapshot,
    policy: Mapping[str, Any],
    api: GitHubApi | None,
    changed_paths: Sequence[str] | None,
) -> tuple[bool, str, list[str]]:
    """Whether one author-report body meets the report gate. Waivers are not applied."""
    try:
        verdict = verify_report(
            body,
            dict(policy),
            repo=pull.repo,
            head=pull.head_sha,
            private=pull.private,
        )
    except Exception as exc:  # noqa: BLE001 — treat validator crashes as fail
        return False, "fail", [f"report verification error: {exc}"]
    if not isinstance(verdict, Mapping):
        return False, "fail", ["verify_report returned a non-object"]
    ok = bool(verdict.get("ok"))
    status = verdict.get("status")
    if not isinstance(status, str) or not status:
        status = "pass" if ok else "fail"
    raw_reasons = verdict.get("reasons") or []
    if not isinstance(raw_reasons, list):
        return False, "fail", ["verify_report reasons missing"]
    reasons = [str(item) for item in raw_reasons]
    if not ok:
        return False, status, reasons
    try:
        report = parse_comment(body)
    except LocalCiError as exc:
        return False, "fail", [f"report parse error: {exc}"]
    claims_omit = (
        report.readme_only
        or report.markdown_only
        or any(run.result == "not_applicable" for run in report.runs)
    )
    if claims_omit:
        confirmed = api is not None and pull_is_markdown_only(api, pull.repo, pull.number)
        if not confirmed:
            if report.markdown_only:
                return False, "fail", [
                    "markdown-only omission is not independently confirmed"
                ]
            return False, "fail", [
                "README-only omission is not independently confirmed"
            ]
    fact_reasons = report_fact_reasons(
        body,
        report,
        base_sha=pull.base_sha,
        changed_paths=changed_paths,
    )
    if fact_reasons and any(
        not report_fact_reasons(
            body, report, base_sha=other, changed_paths=changed_paths
        )
        for other in pull.report_bases
    ):
        # A report made on another base the snapshot allows (the base GitHub
        # recorded for the head, PullSnapshot.report_bases) matches as well.
        fact_reasons = []
    if fact_reasons:
        return False, "fail", fact_reasons
    return True, status, reasons


REVIEW1_MISSING = (
    "local CI report needs the defect-free Review 1 comment of this head before its run;"
    " run the full suite again after that comment"
)
REVIEW1_LATER = (
    "local CI run started before the defect-free Review 1 comment of this head;"
    " run the full suite again after that comment"
)
REVIEW1_UNRECORDED = (
    "local CI report needs the clean Review 1 record of this head before its run;"
    " run the full suite again after that record"
)
"""``report_review_order_reason`` while the hub's review records decide and no clean, counting Review 1 record of the
head names its time (``assess_pull`` ``review_at``)."""
REVIEW1_RECORD_LATER = (
    "local CI run started before the clean Review 1 record of this head;"
    " run the full suite again after that record"
)
"""``report_review_order_reason`` while the hub's review records decide and the run started before the time of the
clean, counting Review 1 record of the head (``assess_pull`` ``review_at``)."""


def report_review_order_reason(
    body: str, first_on_head_at: str, *, missing: str = REVIEW1_MISSING, later: str = REVIEW1_LATER
) -> str | None:
    """Why a local CI report is no Ready evidence because of its order to Review 1; None when the order holds.

    The full suite runs only after the defect-free Review 1 comment of the
    same head (``first_on_head_at``, from ``first_review_on_head_at``; while
    the hub's review records decide, the time of the clean Review 1 record
    of the head, ``missing`` the reason without one and ``later`` the reason
    for a run that started before it). The
    report does not record when its run started, only ``recorded_at`` when
    it ended (truncated to the second) and each job's duration. Every job
    ran between the start and the end, so the start was at the latest
    ``recorded_at`` plus one second minus the longest duration. The report
    is refused only when that latest possible start is before the comment:
    a run that started after the comment is never refused. A body that does
    not parse is left to the report gate, which already refuses it.
    """
    from .a38_review import _utc

    review_at = _utc(first_on_head_at) if first_on_head_at else None
    if review_at is None:
        return missing
    try:
        report = parse_comment(body)
    except LocalCiError:
        return None
    recorded = _utc(report.recorded_at)
    if recorded is None:
        return later
    longest = max((run.duration_s for run in report.runs), default=0.0)
    if not math.isfinite(longest) or longest < 0:
        return later
    latest_start = recorded.timestamp() + 1.0 - longest
    if latest_start < review_at.timestamp():
        return later
    return None


def assess_from_parts(
    *,
    pull: PullSnapshot,
    policy: Mapping[str, Any] | None,
    policy_error: str | None,
    workflow_problems: Sequence[str],
    author_comment: Mapping[str, Any] | None,
    dry_run: bool = False,
    runtime_revision: str | None = None,
    runtime_env: Mapping[str, str] | None = None,
    policy_repo: str | None = None,
    policy_sha: str | None = None,
    api: GitHubApi | None = None,
    write_ready: bool = False,
    write_ready_reason: str = "",
    changed_paths: Sequence[str] | None = None,
    missing_report_reason: str | None = None,
    report_order_reason: str | None = None,
) -> Assessment:
    """The report gate of one pull request. ``report_order_reason`` (from
    ``report_review_order_reason``) refuses a report that otherwise meets
    the gate because its run did not start after the defect-free Review 1
    comment of this head; a report waiver still applies. Observe mode does
    not check it: it depends on the review gate, which does not fail an
    observe assessment either."""
    active_policy_repo = policy_repo or pull.repo
    active_policy_sha = policy_sha or pull.base_sha
    trusted_runtime_revision = (
        _validate_runtime_revision(runtime_revision)
        if runtime_revision is not None
        else resolve_runtime_revision(runtime_env)
    )
    assessment = Assessment(
        ok=False,
        status="fail",
        repo=pull.repo,
        pr=pull.number,
        head_sha=pull.head_sha,
        base_sha=pull.base_sha,
        base_ref=pull.base_ref,
        head_repo=pull.head_repo or pull.repo,
        default_branch=pull.default_branch,
        report_fingerprint=_report_fingerprint(author_comment),
        policy_sha=active_policy_sha,
        private=pull.private,
        closed=pull.state != "open",
        dry_run=dry_run,
        draft=pull.draft,
        write_ready=bool(write_ready),
        write_ready_reason=write_ready_reason if write_ready else "",
        title=pull.title,
        body=pull.body,
        standard_url=blob_url(CENTRAL_REPO, trusted_runtime_revision, POLICY_DOCS),
        policy_url=blob_url(active_policy_repo, active_policy_sha, POLICY_PATH),
        guard_docs_url=blob_url(CENTRAL_REPO, trusted_runtime_revision, GUARD_DOCS),
    )
    if policy is None:
        if policy_error:
            assessment.status = "invalid_policy"
            assessment.reasons = [policy_error]
        else:
            assessment.status = "not_configured"
            assessment.reasons = [
                f"{POLICY_PATH} missing on base {pull.base_sha}; "
                "maintainer must add a valid A38 manifest before the guard can pass"
            ]
        assessment.mode = "enforce"
        _status_bits(assessment)
        assessment.comment_body = build_comment_body(assessment)
        return assessment

    mode = policy.get("mode")
    if mode not in {"enforce", "observe"}:
        assessment.status = "invalid_policy"
        assessment.reasons = [
            "maintainer config error: policy mode must be enforce|observe"
        ]
        assessment.mode = "enforce"
        _status_bits(assessment)
        assessment.comment_body = build_comment_body(assessment)
        return assessment
    assessment.mode = mode
    jobs = policy.get("jobs") or []
    assessment.required_names = [
        str(j.get("name")) for j in jobs if isinstance(j, Mapping) and j.get("name")
    ]

    reasons: list[str] = []
    if policy_error:
        reasons.append(policy_error)
    reasons.extend(workflow_problems)

    if reasons:
        assessment.status = "fail"
        assessment.reasons = reasons
        assessment.ok = False
        _status_bits(assessment)
        assessment.comment_body = build_comment_body(assessment)
        return assessment

    if author_comment is None:
        if assessment.write_ready:
            _apply_write_ready_pass(assessment)
            return assessment
        assessment.status = "fail"
        assessment.reasons = [
            missing_report_reason
            or "no author local-CI report comment on this pull request"
        ]
        assessment.ok = False
        _status_bits(assessment)
        assessment.comment_body = build_comment_body(assessment)
        return assessment

    body = author_comment.get("body")
    if not isinstance(body, str):
        if assessment.write_ready:
            _apply_write_ready_pass(assessment)
            return assessment
        assessment.status = "fail"
        assessment.reasons = ["author report comment body missing"]
        _status_bits(assessment)
        assessment.comment_body = build_comment_body(assessment)
        return assessment

    ok, status, reasons = _report_body_outcome(
        body,
        pull=pull,
        policy=policy,
        api=api,
        changed_paths=changed_paths,
    )
    if ok and report_order_reason is not None and mode == "enforce":
        # Observe does not check the order: the review gate it depends on does not fail observe either.
        ok, status, reasons = False, "fail", [report_order_reason]
    assessment.report_status = status
    if ok:
        assessment.ok = True
        assessment.status = status
        assessment.reasons = reasons
        _status_bits(assessment)
        assessment.comment_body = build_comment_body(assessment)
        return assessment

    if assessment.write_ready:
        _apply_write_ready_pass(assessment)
        return assessment

    assessment.ok = False
    assessment.status = status
    assessment.reasons = reasons
    _status_bits(assessment)
    assessment.comment_body = build_comment_body(assessment)
    return assessment


def load_base_policy(
    api: GitHubApi, repo: str, base_sha: str
) -> tuple[dict[str, Any] | None, str | None]:
    text = fetch_policy_text(api, repo, base_sha)
    if text is None:
        return None, None
    try:
        policy = load_policy(text)
    except Exception as exc:  # noqa: BLE001
        return None, (
            f"maintainer config error: invalid {POLICY_PATH} on base {base_sha}: {exc}"
        )
    if not isinstance(policy, dict):
        return None, f"maintainer config error: load_policy did not return an object"
    return policy, None


def collect_comments(api: GitHubApi, repo: str, number: int) -> list[dict[str, Any]]:
    raw = api.paginate(f"/repos/{repo}/issues/{number}/comments")
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            out.append(item)
    return out


def _report_fingerprint(comment: Mapping[str, Any] | None) -> str:
    if comment is None:
        return ""
    payload = [comment.get("id"), comment.get("updated_at"), comment.get("body")]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def collaborator_has_write(
    api: GitHubApi, repo: str, login: str, expected_id: int
) -> bool:
    """True when a GitHub User login currently has write/maintain/admin on repo.

    Fail-closed for the exemption only: malformed logins, 404, 401/403 and other
    non-2xx responses, missing/non-User type, identity mismatch or non-write
    roles return False without raising so assessment can continue without the
    waiver. Bots and Apps never qualify even with admin and an alphanumeric login.
    """
    if not isinstance(login, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", login):
        return False
    if type(expected_id) is not int:
        return False
    status, data, _ = api.request(
        "GET",
        f"/repos/{repo}/collaborators/{urllib.parse.quote(login)}/permission",
    )
    if status == 404 or not 200 <= status < 300:
        return False
    if not isinstance(data, Mapping):
        return False
    if data.get("permission") not in {"write", "maintain", "admin"}:
        return False
    user = data.get("user")
    if not isinstance(user, Mapping):
        return False
    payload_id = user.get("id")
    if type(payload_id) is not int or payload_id != expected_id:
        return False
    if user.get("type") != "User":
        return False
    payload_login = user.get("login")
    if not isinstance(payload_login, str) or payload_login != login:
        return False
    return True


class _TimelineUnavailable(Exception):
    """The issue timeline cannot be read (401, 403, or 404 while paginating)."""


def _iter_timeline_events(
    api: GitHubApi, repo: str, number: int
) -> Iterator[Any]:
    """Issue timeline events newest-first.

    A permission or missing-resource error while paginating becomes
    ``_TimelineUnavailable``. Rate limits and other pagination errors still
    raise.
    """
    path = f"/repos/{repo}/issues/{number}/timeline"
    try:
        yield from api.iter_pages_newest_first(path)
    except RuntimeError as exc:
        if not _is_guard_error(exc):
            raise
        _reraise_rate_limit(exc)
        message = str(exc)
        if (
            "denied (401)" in message
            or "denied (403)" in message
            or "HTTP 404 while paginating" in message
        ):
            raise _TimelineUnavailable from exc
        raise


def load_ready_timeline(
    api: GitHubApi, repo: str, number: int
) -> tuple[str, tuple[int, str] | None]:
    """Return ``("ok", actor_or_none)`` or ``("unavailable", None)``.

    HTTP 404 of the timeline is unavailable while paginating. 401/403 are
    unavailable. Other pagination errors still raise.
    """
    try:
        for event in _iter_timeline_events(api, repo, number):
            if not isinstance(event, Mapping):
                continue
            if event.get("event") != "ready_for_review":
                continue
            created_at = event.get("created_at")
            event_id = event.get("id")
            if not isinstance(created_at, str) or type(event_id) is not int:
                continue
            actor = event.get("actor")
            if not isinstance(actor, Mapping):
                continue
            if actor.get("type") != "User":
                continue
            login = actor.get("login")
            actor_id = actor.get("id")
            if not isinstance(login, str) or type(actor_id) is not int:
                continue
            return "ok", (actor_id, login)
    except _TimelineUnavailable:
        return "unavailable", None
    return "ok", None


def load_draft_hold(
    api: GitHubApi, repo: str, number: int, *, guard_user_id: int
) -> tuple[str, DraftHold | None]:
    """The newest human draft hold, or a reason no hold can be read.

    Returns ``("ok", draft_hold_or_none)``, ``("pending", None)`` when no hold
    is found and the newest relevant event is a ``ready_for_review``, or
    ``("unavailable", None)`` when the timeline or the newest draft event
    cannot be read. A timeline entry that is not a mapping, or that carries no
    readable ``event`` string, is unavailable because it could hide a draft
    event. A draft event whose actor is not a mapping or whose actor type is
    missing or empty is unavailable. A non-``User`` draft event does not hold.
    The guard's own draft event does not hold. A newer ``User`` ready event
    releases an older draft event, so no hold remains; older draft events do
    not change that. A malformed ready event is skipped, as the existing
    ready-actor timeline reader skips it, but it still makes the state pending.
    The caller decides whether a pending state still blocks a mutation.
    """
    newest_is_ready = False
    seen_event = False
    ready_released = False
    try:
        for event in _iter_timeline_events(api, repo, number):
            if not isinstance(event, Mapping):
                return "unavailable", None
            kind = event.get("event")
            if not isinstance(kind, str) or not kind:
                return "unavailable", None
            if kind not in {"ready_for_review", "convert_to_draft"}:
                continue
            if not seen_event:
                seen_event = True
                newest_is_ready = kind == "ready_for_review"
            created_at = event.get("created_at")
            event_id = event.get("id")
            actor = event.get("actor")
            if kind == "ready_for_review":
                if ready_released:
                    continue
                if not isinstance(created_at, str) or type(event_id) is not int:
                    continue
                if not isinstance(actor, Mapping):
                    continue
                if actor.get("type") != "User":
                    continue
                login = actor.get("login")
                actor_id = actor.get("id")
                if not isinstance(login, str) or type(actor_id) is not int:
                    continue
                # A person's Ready event ends every older hold. Keep walking
                # so an older draft event still cannot hold.
                ready_released = True
                continue
            if ready_released:
                # Older than the newest person's Ready event, so it cannot
                # hold, and its shape no longer matters.
                continue
            if not isinstance(actor, Mapping):
                return "unavailable", None
            actor_type = actor.get("type")
            if not isinstance(actor_type, str) or not actor_type:
                return "unavailable", None
            if actor_type != "User":
                continue
            if not isinstance(created_at, str) or type(event_id) is not int:
                return "unavailable", None
            login = actor.get("login")
            actor_id = actor.get("id")
            if not isinstance(login, str) or not login or type(actor_id) is not int:
                return "unavailable", None
            if actor_id == guard_user_id:
                continue
            return "ok", DraftHold(actor_id=actor_id, login=login, created_at=created_at)
    except _TimelineUnavailable:
        return "unavailable", None
    if newest_is_ready:
        return "pending", None
    return "ok", None


def ready_event_actor(
    event_name: str, payload: Mapping[str, Any]
) -> tuple[int, str] | None:
    """User who just marked Ready, from the webhook payload, or None.

    Used so a write collaborator's Ready click is not lost when the issue
    timeline has not yet recorded the ``ready_for_review`` event.
    """
    if event_name not in {"pull_request", "pull_request_target"}:
        return None
    if payload.get("action") != "ready_for_review":
        return None
    sender = payload.get("sender")
    if not isinstance(sender, Mapping):
        return None
    if sender.get("type") != "User":
        return None
    login = sender.get("login")
    uid = sender.get("id")
    if not isinstance(login, str) or type(uid) is not int:
        return None
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", login):
        return None
    return uid, login


def _actor_has_write(
    api: GitHubApi, snap: PullSnapshot, actor: tuple[int, str] | None
) -> bool:
    if actor is None:
        return False
    actor_id, actor_login = actor
    return collaborator_has_write(api, snap.repo, actor_login, actor_id)


def resolve_write_ready(
    api: GitHubApi,
    snap: PullSnapshot,
    *,
    event_actor: tuple[int, str] | None = None,
) -> tuple[bool, str]:
    """Whether the author-report gate is waived for this snapshot.

    Draft does not skip the Ready-actor path: after a write collaborator
    marks Ready, a lagged timeline or an auto-draft must still see them.
    """
    if snap.author_type == "User" and collaborator_has_write(
        api, snap.repo, snap.author_login, snap.author_id
    ):
        return True, "author has write"
    status, ready_actor = load_ready_timeline(api, snap.repo, snap.number)
    if status == "unavailable":
        return False, ""
    if ready_actor is not None:
        if _actor_has_write(api, snap, ready_actor):
            return True, "ready by write collaborator"
        return False, ""
    if _actor_has_write(api, snap, event_actor):
        return True, "ready by write collaborator"
    return False, ""


def migration_approval(api: GitHubApi, pull: PullSnapshot) -> str:
    """Return a fingerprint of a maintainer approval of this head, or empty.

    An APPROVED review is enough. The review body is ignored. The review must
    be on the current head, from someone other than the author, who currently
    has write, maintain or admin. A changes request from such a person blocks.
    """
    reviews = api.paginate(f"/repos/{pull.repo}/pulls/{pull.number}/reviews")
    latest: dict[int, Mapping[str, Any]] = {}
    for review in reviews:
        if not isinstance(review, Mapping):
            raise GuardError("review response must contain objects")
        state = review.get("state")
        if state not in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            continue
        user = review.get("user")
        if not isinstance(user, Mapping) or type(user.get("id")) is not int:
            raise GuardError("review author identity missing")
        uid = user["id"]
        if uid == pull.author_id:
            continue
        if type(review.get("id")) is not int or not isinstance(review.get("submitted_at"), str):
            raise GuardError("submitted review identity/timestamp missing")
        if review.get("commit_id") != pull.head_sha:
            continue
        previous = latest.get(uid)
        key = (review["submitted_at"], review["id"])
        if previous is None or key > (previous["submitted_at"], previous["id"]):
            latest[uid] = review
    approved: list[tuple[int, int, str]] = []
    for uid, review in latest.items():
        if review.get("commit_id") != pull.head_sha:
            continue
        state = review["state"]
        if state not in {"APPROVED", "CHANGES_REQUESTED"}:
            continue
        login = review["user"].get("login")
        if not isinstance(login, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", login):
            # Bot/app or malformed identities cannot authorize a human policy
            # migration, and their reviews must not invalidate ordinary reports.
            continue
        permission_status, permission = api.get_optional(
            f"/repos/{pull.repo}/collaborators/{urllib.parse.quote(login)}/permission"
        )
        if permission_status == 404:
            continue  # Public-repository reviewer without collaborator access.
        if not 200 <= permission_status < 300:
            raise GuardError(f"reviewer permission lookup HTTP {permission_status}")
        if not isinstance(permission, Mapping):
            raise GuardError("reviewer permission response invalid")
        actor = permission.get("user")
        if not isinstance(actor, Mapping) or actor.get("id") != uid:
            raise GuardError("reviewer permission identity mismatch")
        role = permission.get("permission")
        if role not in {"write", "maintain", "admin"}:
            continue
        if state == "CHANGES_REQUESTED":
            return ""
        approved.append((uid, review["id"], str(role)))
    if not approved:
        return ""
    return hashlib.sha256(json.dumps(sorted(approved)).encode()).hexdigest()


def _attach_trusted_config(assessment: Assessment, trusted: TrustedGuardConfig) -> None:
    assessment.default_branch = trusted.trusted_default_branch
    assessment.trusted_default_branch = trusted.trusted_default_branch
    assessment.config_revision = trusted.config_revision
    assessment.config_fingerprint = trusted.fingerprint
    assessment.scope_decision = trusted.decision
    assessment.scope_reason = trusted.reason
    assessment.workflow_approval_enabled = bool((trusted.config or {}).get("workflow_approval", {}).get("enabled", False))
    assessment.environment_approval_enabled = bool(
        (trusted.config or {}).get("environment_approval", {}).get("enabled", False)
    )
    assessment.lifecycle_enabled = bool((trusted.config or {}).get("lifecycle", {}).get("enabled", False))


def _out_of_scope_assessment(
    snap: PullSnapshot, trusted: TrustedGuardConfig, *, dry_run: bool
) -> Assessment:
    """Configured exclusion: clear target status only; no report/policy/approval work."""
    assessment = Assessment(
        ok=True,
        status="not_applicable",
        closed=False,
        reasons=[trusted.reason],
        repo=snap.repo,
        pr=snap.number,
        head_sha=snap.head_sha,
        base_sha=snap.base_sha,
        base_ref=snap.base_ref,
        default_branch=trusted.trusted_default_branch,
        trusted_default_branch=trusted.trusted_default_branch,
        config_revision=trusted.config_revision,
        config_fingerprint=trusted.fingerprint,
        scope_decision=trusted.decision,
        scope_reason=trusted.reason,
        head_repo=snap.head_repo,
        private=snap.private,
        required_names=[],
        mode="enforce",
        context=status_context_enforce(snap.base_ref),
        state_for_status="success",
        description=truncate_desc(NOT_APPLICABLE_DESCRIPTION),
        comment_body="",
        skip_publish=False,
        dry_run=dry_run,
        draft=snap.draft,
        title=snap.title,
        body=snap.body,
        review_ok=True,
        review_reasons=[],
    )
    _attach_trusted_config(assessment, trusted)
    return assessment


def _snapshot_matches_assessment(fresh: PullSnapshot, assessment: Assessment) -> bool:
    expected_state = "closed" if assessment.closed else "open"
    trusted = assessment.trusted_default_branch or assessment.default_branch
    return (
        fresh.head_sha == assessment.head_sha
        and fresh.base_sha == assessment.base_sha
        and fresh.base_ref == assessment.base_ref
        and fresh.default_branch == trusted
        and fresh.head_repo == assessment.head_repo
        and fresh.private == assessment.private
        and fresh.state == expected_state
        and fresh.draft == assessment.draft
        and fresh.title == assessment.title
        and fresh.body == assessment.body
    )


def _trusted_config_matches(
    api: GitHubApi, snap: PullSnapshot, assessment: Assessment
) -> bool:
    """Re-resolve trusted config; reject changed revision, content or scope decision."""
    if not assessment.config_revision and not assessment.scope_decision:
        return True
    trusted = resolve_trusted_guard_config(api, snap)
    return (
        trusted.trusted_default_branch
        == (assessment.trusted_default_branch or assessment.default_branch)
        and trusted.config_revision == assessment.config_revision
        and trusted.fingerprint == assessment.config_fingerprint
        and trusted.decision == assessment.scope_decision
    )


def _active_policy(
    api: GitHubApi, snap: PullSnapshot
) -> tuple[dict[str, Any] | None, str | None, str, str, str]:
    """Policy the report gate verifies, including an approved head migration."""
    policy, policy_error = load_base_policy(api, snap.repo, snap.base_sha)
    base_mode = policy.get("mode") if policy else "enforce"
    approval = migration_approval(api, snap)
    # Displayed policy_repo keeps head provenance for approved migrations.
    # Source access for head objects always uses the base/target repository.
    policy_repo, policy_sha = snap.repo, snap.base_sha
    if approval:
        head_policy, head_error = load_base_policy(api, snap.repo, snap.head_sha)
        policy, policy_error = head_policy, head_error
        if policy is not None:
            policy = dict(policy, mode=base_mode)
        policy_repo, policy_sha = snap.head_repo or snap.repo, snap.head_sha
    return policy, policy_error, approval, policy_repo, policy_sha


def select_gate_report(
    api: GitHubApi,
    snap: PullSnapshot,
    comments: Sequence[Mapping[str, Any]],
    *,
    policy: Mapping[str, Any] | None,
    changed_paths: Sequence[str] | None,
) -> tuple[Mapping[str, Any] | None, str | None]:
    """Newest qualifying author report created after the head commit."""
    from .a38_review import _head_committed_at

    def meets(body: str) -> bool:
        if not isinstance(policy, Mapping):
            return False
        ok, _status, _reasons = _report_body_outcome(
            body,
            pull=snap,
            policy=policy,
            api=api,
            changed_paths=changed_paths,
        )
        return ok

    return choose_author_report(
        comments,
        snap.author_id,
        committed_at=_head_committed_at(api, snap.repo, snap.head_sha),
        meets=meets,
    )


def _gate_report(
    api: GitHubApi,
    snap: PullSnapshot,
    comments: Sequence[Mapping[str, Any]],
    *,
    policy: Mapping[str, Any] | None,
    changed_paths: Sequence[str] | None,
    local_ci: local_ci_gate.Records | None,
) -> tuple[Mapping[str, Any] | None, str | None]:
    """``select_gate_report`` on the report comments, or - while the hub's local CI records decide (``local_ci``) - on
    the records of the head in the shape of the author's report comments (``local_ci_gate.as_comments``), so the same
    selection and report gate judge them; no report comment counts then. Without a record that is a report, the
    absence names why (``local_ci_gate.absent``)."""
    if local_ci is None:
        return select_gate_report(api, snap, comments, policy=policy, changed_paths=changed_paths)
    if local_ci.unread is not None:
        return None, local_ci_gate.absent(local_ci)
    pull = (snap.repo, snap.head_sha, snap.author_id)
    reports = local_ci_gate.as_comments(local_ci, policy, pull=pull, changed_paths=changed_paths)
    found, absence = select_gate_report(api, snap, reports, policy=policy, changed_paths=changed_paths)
    return found, absence if found is not None or absence is not None else local_ci_gate.absent(local_ci)


def reload_gate_report(
    api: GitHubApi,
    snap: PullSnapshot,
    comments: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """Re-read the report the gate would select. Used to detect a comment change."""
    policy, _error, _approval, _repo, _sha = _active_policy(api, snap)
    entries = list_pull_files(api, snap.repo, snap.number)
    paths = None if entries is None else github_file_paths(entries)
    comment, _absence = select_gate_report(
        api, snap, comments, policy=policy, changed_paths=paths
    )
    return comment


def assess_pull(
    api: GitHubApi,
    repo: str,
    number: int,
    *,
    dry_run: bool = False,
    pull: PullSnapshot | None = None,
    runtime_revision: str | None = None,
    runtime_env: Mapping[str, str] | None = None,
    event_actor: tuple[int, str] | None = None,
    classes: bool | None = None,
    local_ci: local_ci_gate.Records | None = None,
    review_at: str | None = None,
) -> Assessment:
    """The guard's assessment of one pull request. ``local_ci``: the hub's local CI records of the head while they
    decide (switch ``records_decide``, ``local_ci_gate``); in the shape of the author's report comments they take the
    place of those, and no report comment counts then. None: the author's report comment decides, as before.
    ``review_at``: while the hub's review records decide, the time of the clean, counting Review 1 record of exactly
    this head ('' without one), which takes the place of the first defect-free Review 1 comment's time in the order of
    the report to Review 1 (``report_review_order_reason``, ``REVIEW1_UNRECORDED`` without one). None: the comments'
    time, as before."""
    # ``classes``: the hub's switch finding_classes (ADR-2294); None takes
    # this run's (``classes_now``), off unless the run read it on.
    review_switch = {"classes": True} if classes_now(classes) else {}
    snap = pull or fetch_pull(api, repo, number)
    # Closed no-op happens before trusted config lookup.
    if snap.state != "open":
        return Assessment(
            ok=True, status="closed", closed=True, skip_publish=True,
            reasons=["pull request is closed; nothing to reconcile"],
            repo=snap.repo, pr=snap.number, head_sha=snap.head_sha,
            base_sha=snap.base_sha, base_ref=snap.base_ref,
            default_branch=snap.default_branch,
            trusted_default_branch=snap.default_branch,
            head_repo=snap.head_repo, private=snap.private,
            state_for_status="", dry_run=dry_run, draft=snap.draft,
            review_ok=True, review_reasons=[],
        )
    # Open PRs require trusted default_branch metadata to locate configuration.
    if not snap.default_branch:
        raise GuardError("pull repository default_branch missing or invalid")
    trusted = resolve_trusted_guard_config(api, snap)
    if trusted.decision == "exclude":
        return _out_of_scope_assessment(snap, trusted, dry_run=dry_run)
    policy, policy_error, approval, policy_repo, policy_sha = _active_policy(api, snap)
    # One GitHub inventory for the docs write-ready waivers. A guard-docs change
    # set waives only the author report: a bytes change of any workflow file,
    # the guard workflow included, stays a policy migration.
    entries = list_pull_files(api, snap.repo, snap.number)
    paths = None if entries is None else github_file_paths(entries)
    markdown_only, guard_docs_only = markdown_and_guard_docs_only(paths)
    workflow_problems: list[str] = []
    if policy is not None and policy_error is None:
        workflow_problems = check_workflows_against_policy(
            api,
            snap.repo,
            head_sha=snap.head_sha,
            base_sha=snap.base_sha,
            policy=policy,
            allow_changes=bool(approval),
        )
    migration_problems = check_pr_guard_config_migration(
        api, snap, allow_changes=bool(approval)
    )
    # Resolve the merge base only when the strict comparison found candidate
    # bytes changes. A pull request that touches neither a workflow nor
    # pr-guard.json keeps today's request pattern.
    merge_base_sha: str | None = None
    if (
        any(reason.endswith(_APPROVAL_SUFFIX) for reason in workflow_problems)
        or migration_problems
    ):
        merge_base_sha = fetch_merge_base(
            api, snap.repo, snap.base_sha, snap.head_sha
        )
        if merge_base_sha is not None:
            if policy is not None and policy_error is None:
                workflow_problems = check_workflows_against_policy(
                    api,
                    snap.repo,
                    head_sha=snap.head_sha,
                    base_sha=snap.base_sha,
                    policy=policy,
                    allow_changes=bool(approval),
                    merge_base_sha=merge_base_sha,
                )
            migration_problems = check_pr_guard_config_migration(
                api,
                snap,
                allow_changes=bool(approval),
                merge_base_sha=merge_base_sha,
            )
    workflow_problems.extend(migration_problems)
    comments = collect_comments(api, snap.repo, snap.number)
    author_comment, absence = _gate_report(
        api, snap, comments, policy=policy, changed_paths=paths, local_ci=local_ci
    )
    write_ready, write_ready_reason = resolve_write_ready(
        api, snap, event_actor=event_actor
    )
    if not write_ready and markdown_only:
        write_ready = True
        write_ready_reason = "markdown-only change set"
    elif not write_ready and guard_docs_only:
        write_ready = True
        write_ready_reason = "guard-docs change set"
    elif (
        not write_ready
        and snap.private is False
        and public_ci_on_github(trusted.config)
    ):
        write_ready = True
        write_ready_reason = PUBLIC_WAIVER
    from .a38_review import evaluate_review_gate

    # Read before the report gate: a report counts only when its run started
    # after the defect-free Review 1 comment of this head.
    review_record: dict[str, Any] = {}
    review_ok, review_reasons = evaluate_review_gate(
        api,
        repo=snap.repo,
        number=snap.number,
        head=snap.head_sha,
        base_sha=snap.review_base_sha or snap.base_sha,
        author_id=snap.author_id,
        comments=comments,
        markdown_only=markdown_only,
        one_review_author=one_review_for(trusted.config, snap.author_login),
        record=review_record,
        rules_base_sha=snap.base_sha,
        **review_switch,
    )
    report_body = author_comment.get("body") if author_comment is not None else None
    first_at = str(review_record.get("first_on_head_at") or "") if review_at is None else review_at
    by_record = review_at is not None
    missing = REVIEW1_UNRECORDED if by_record else REVIEW1_MISSING
    later = REVIEW1_RECORD_LATER if by_record else REVIEW1_LATER
    order_reason = (
        report_review_order_reason(report_body, first_at, missing=missing, later=later)
        if isinstance(report_body, str)
        else None
    )
    assessment = assess_from_parts(
        pull=snap,
        policy=policy,
        policy_error=policy_error,
        workflow_problems=workflow_problems,
        author_comment=author_comment,
        dry_run=dry_run,
        runtime_revision=runtime_revision,
        runtime_env=runtime_env,
        policy_repo=policy_repo,
        policy_sha=policy_sha,
        api=api,
        write_ready=write_ready,
        write_ready_reason=write_ready_reason,
        changed_paths=paths,
        missing_report_reason=absence,
        report_order_reason=order_reason,
    )
    assessment.approval_fingerprint = approval
    assessment.event_actor = event_actor
    _attach_trusted_config(assessment, trusted)
    commits = fetch_pull_commits(api, snap.repo, snap.number)
    attribution: list[str] = []
    try:
        patterns = attribution_patterns_from_env()
    except AttributionPatternsError as exc:
        # Without patterns the scan cannot run: a hard fail, never a pass.
        attribution.append(str(exc))
    else:
        attribution.extend(
            find_tool_attribution(snap.title, source="PR title", patterns=patterns)
        )
        attribution.extend(
            find_tool_attribution(snap.body, source="PR body", patterns=patterns)
        )
        company = company_accounts(trusted.config)
        for commit in commits:
            attribution.extend(_commit_attribution_reasons(commit, patterns))
            attribution.extend(company_commit_reasons(commit, patterns, company))
    if attribution:
        assessment.ok = False
        assessment.status = "fail"
        assessment.reasons = attribution + list(assessment.reasons)
        assessment.hard_fail = True
        _status_bits(assessment)
        assessment.comment_body = build_comment_body(assessment)
    assessment.report_gate_ok = (
        assessment.ok and assessment.status == "pass" and not assessment.hard_fail
    )
    _apply_review_result(assessment, review_ok, review_reasons)
    _apply_review_record(assessment, review_record)
    return assessment


def _find_own_marked_comment(
    comments: Sequence[Mapping[str, Any]], own_id: int, marker: str
) -> Mapping[str, Any] | None:
    owned: list[tuple[str, int, Mapping[str, Any]]] = []
    for comment in comments:
        user = comment.get("user") or {}
        if not isinstance(user, Mapping) or user.get("id") != own_id:
            continue
        # Never trust type==Bot alone; numeric id must match the resolved actor.
        body = comment.get("body")
        if not isinstance(body, str) or marker not in body:
            continue
        cid = comment.get("id")
        if not isinstance(cid, int):
            continue
        updated = comment.get("updated_at") or comment.get("created_at") or ""
        if not isinstance(updated, str):
            updated = ""
        owned.append((updated, cid, comment))
    if not owned:
        return None
    owned.sort(key=lambda item: (item[0], item[1]))
    return owned[-1][2]


def _find_own_guard_comment(
    comments: Sequence[Mapping[str, Any]], own_id: int
) -> Mapping[str, Any] | None:
    return _find_own_marked_comment(comments, own_id, GUARD_MARKER)


def _legacy_approval_comment(body: object) -> bool:
    """Previous guard posted approval under the welcome marker.

    The structured titles are the lines after ``EN:`` and ``DE:``. A Draft
    instructions comment is not this comment, even if later text mentions
    approval.
    """
    if not isinstance(body, str) or GUARD_MARKER not in body:
        return False
    if "\nEN:\nDraft instructions\n" in body:
        return False
    return (
        "\nEN:\nApproval required\n" in body
        and "\nDE:\nFreigabe nötig\n" in body
    )


def _sync_approval_comment(
    api: GitHubApi,
    assessment: Assessment,
    comments: Sequence[Mapping[str, Any]],
    own_id: int,
    *,
    delete_only: bool = False,
) -> None:
    """Post, update, or remove the extra approval comment.

    The welcome comment is independent. This comment exists while changed
    bytes still need a maintainer approval, including when the pull request
    is Ready. It is removed when that approval is no longer required.
    ``delete_only`` removes a leftover approval comment and never posts one.
    That includes a previous-guard comment that still uses the welcome marker
    with the titles Approval required and Freigabe nötig. A Draft instructions
    comment stays.
    """
    wanted = None if delete_only else build_approval_comment(assessment)
    existing = _find_own_marked_comment(comments, own_id, APPROVAL_MARKER)
    if wanted is None:
        targets: list[int] = []
        if existing is not None and isinstance(existing.get("id"), int):
            targets.append(existing["id"])
        # Only the exclusion path deletes the old welcome-marker approval.
        # The normal path may already have replaced that same comment with
        # the current welcome, while this list still holds the previous body.
        if delete_only:
            for comment in comments:
                user = comment.get("user") or {}
                if not isinstance(user, Mapping) or user.get("id") != own_id:
                    continue
                if not _legacy_approval_comment(comment.get("body")):
                    continue
                cid = comment.get("id")
                if isinstance(cid, int) and cid not in targets:
                    targets.append(cid)
        if not targets:
            return
        for cid in targets:
            status, _data, _ = api.request(
                "DELETE",
                f"/repos/{assessment.repo}/issues/comments/{cid}",
                retry=False,
            )
            if status in {401, 403}:
                raise GuardError(f"GitHub API denied ({status}) deleting approval comment")
            if status not in {200, 204}:
                raise GuardError(f"approval comment delete HTTP {status}")
            assessment.writes.append(f"comment:approval:delete:{cid}")
        return
    if existing is not None and existing.get("body") == wanted:
        assessment.writes.append("comment:approval:unchanged")
        return
    if existing is not None:
        cid = existing["id"]
        status, _data, _ = api.request(
            "PATCH",
            f"/repos/{assessment.repo}/issues/comments/{cid}",
            body={"body": wanted},
            retry=False,
        )
        if status in {401, 403}:
            raise GuardError(f"GitHub API denied ({status}) updating approval comment")
        if status < 200 or status >= 300:
            raise GuardError(f"approval comment update HTTP {status}")
        assessment.writes.append(f"comment:approval:update:{cid}")
        return
    status, data, _ = api.request(
        "POST",
        f"/repos/{assessment.repo}/issues/{assessment.pr}/comments",
        body={"body": wanted},
        retry=False,
    )
    if status in {401, 403}:
        raise GuardError(f"GitHub API denied ({status}) creating approval comment")
    if status < 200 or status >= 300:
        raise GuardError(f"approval comment create HTTP {status}")
    new_id = data.get("id") if isinstance(data, dict) else None
    assessment.writes.append(f"comment:approval:create:{new_id}")


def _existing_status(
    api: GitHubApi, repo: str, sha: str, context: str
) -> Mapping[str, Any] | None:
    # Combined status statuses list; paginate carefully.
    items = api.paginate(f"/repos/{repo}/commits/{sha}/statuses")
    for item in items:
        if isinstance(item, dict) and item.get("context") == context:
            return item
    return None


def publish_assessment(
    api: GitHubApi,
    assessment: Assessment,
    *,
    force: bool = False,
    classes: bool | None = None,
) -> Assessment:
    # ``classes`` as in ``assess_pull``.
    review_switch = {"classes": True} if classes_now(classes) else {}
    if assessment.skip_publish:
        return assessment
    if assessment.closed:
        assessment.writes.append("skipped:closed")
        return assessment
    if assessment.dry_run:
        assessment.writes.append("dry-run")
        return assessment

    # Re-read PR and trusted config before any successful publication.
    fresh = fetch_pull(api, assessment.repo, assessment.pr)
    if not _snapshot_matches_assessment(fresh, assessment):
        raise GuardError("pull head/base/state changed before publish; retry assessment")
    if not _trusted_config_matches(api, fresh, assessment):
        raise GuardError(
            "trusted pr-guard configuration changed before publish; retry assessment"
        )

    def _post_status(
        context: str,
        state: str,
        description: str,
        *,
        require_report: bool,
    ) -> None:
        prev = _existing_status(api, assessment.repo, assessment.head_sha, context)
        if state == "success" and assessment.status != "not_applicable" and assessment.mode == "enforce":
            from .a38_review import evaluate_review_gate

            gate_comments = collect_comments(api, assessment.repo, assessment.pr)
            gate_markdown, _gate_guard_docs = pull_markdown_and_guard_docs(
                api, assessment.repo, assessment.pr
            )
            gate_record: dict[str, Any] = {}
            gate_ok, gate_reasons = evaluate_review_gate(
                api,
                repo=assessment.repo,
                number=assessment.pr,
                head=assessment.head_sha,
                base_sha=fresh.base_sha,
                author_id=fresh.author_id,
                comments=gate_comments,
                markdown_only=gate_markdown,
                one_review_author=one_review_for(
                    resolve_trusted_guard_config(api, fresh).config,
                    fresh.author_login,
                ),
                record=gate_record,
                **review_switch,
            )
            _apply_review_record(assessment, gate_record)
            if not gate_ok:
                # Statuses are append-only. Never leave or write enforce success
                # once the declaration is gone. A non-draft retries assessment.
                assessment.review_ok = False
                assessment.review_reasons = list(gate_reasons)
                if not assessment.draft:
                    raise GuardError(
                        "review completion changed before publish; retry assessment"
                    )
                prev_gate = _existing_status(
                    api, assessment.repo, assessment.head_sha, context
                )
                prev_gate_state = (
                    (prev_gate or {}).get("state") if isinstance(prev_gate, dict) else None
                )
                if prev_gate_state == "success":
                    reason = gate_reasons[0] if gate_reasons else "review completion missing"
                    state = "failure"
                    description = truncate_desc(f"review_fail: {reason}")
                    require_report = False
                else:
                    assessment.writes.append("status:skipped:draft")
                    return
        if state == "success":
            latest_pull = fetch_pull(api, assessment.repo, assessment.pr)
            if not _snapshot_matches_assessment(latest_pull, assessment):
                raise GuardError("pull changed before publish; retry assessment")
            if not _trusted_config_matches(api, latest_pull, assessment):
                raise GuardError(
                    "trusted pr-guard configuration changed before publish; "
                    "retry assessment"
                )
            if assessment.status == "not_applicable":
                if assessment.scope_decision != "exclude":
                    raise GuardError(
                        "pull head/base/state changed before publish; retry assessment"
                    )
            elif require_report:
                current_comments = collect_comments(api, assessment.repo, assessment.pr)
                current_report = reload_gate_report(api, fresh, current_comments)
                if _report_fingerprint(current_report) != assessment.report_fingerprint:
                    raise GuardError(
                        "author report changed before publish; retry assessment"
                    )
                if migration_approval(api, fresh) != assessment.approval_fingerprint:
                    raise GuardError(
                        "maintainer approval changed before publish; retry assessment"
                    )
            if (
                state == "success"
                and assessment.write_ready
                and assessment.status == "pass"
                and not _report_accepted(assessment)
            ):
                still_ready, _ = resolve_write_ready(
                    api, latest_pull, event_actor=assessment.event_actor
                )
                docs_waiver = _docs_report_waiver(
                    assessment.write_ready_reason
                ) and pull_is_guard_docs_only(
                    api, latest_pull.repo, latest_pull.number
                )
                public_waiver = still_waived(
                    assessment.write_ready_reason, latest_pull
                )
                if not still_ready and not docs_waiver and not public_waiver:
                    raise GuardError(
                        "write-ready waiver changed before publish; retry assessment"
                    )
        if (
            prev is not None
            and prev.get("state") == state
            and (prev.get("description") or "") == description
            and not force
        ):
            assessment.writes.append(f"status:unchanged:{context}")
            return
        payload = {
            "state": state,
            "description": description,
            "context": context,
        }
        status, _data, _ = api.request(
            "POST",
            f"/repos/{assessment.repo}/statuses/{assessment.head_sha}",
            body=payload,
            retry=False,
        )
        if status in {401, 403}:
            raise GuardError(f"GitHub API denied ({status}) creating status")
        if status < 200 or status >= 300:
            raise GuardError(f"status create HTTP {status}")
        assessment.writes.append(f"status:create:{context}")

    # Configured exclusions: clear the target-branch status only. Do not write
    # the welcome or a new approval comment. Delete a leftover approval comment,
    # including a previous one under the welcome marker whose titles are
    # Approval required and Freigabe nötig. Do not delete Draft instructions.
    # Do not touch another context.
    if assessment.status == "not_applicable":
        if assessment.scope_decision != "exclude":
            raise GuardError(
                "pull head/base/state changed before publish; retry assessment"
            )
        _post_status(
            assessment.context or status_context_enforce(assessment.base_ref),
            "success",
            assessment.description or truncate_desc(NOT_APPLICABLE_DESCRIPTION),
            require_report=False,
        )
        own_id, _own_login = api.resolve_own_user()
        comments = collect_comments(api, assessment.repo, assessment.pr)
        _sync_approval_comment(
            api, assessment, comments, own_id, delete_only=True
        )
        return assessment

    own_id, _own_login = api.resolve_own_user()
    comments = collect_comments(api, assessment.repo, assessment.pr)
    latest = reload_gate_report(api, fresh, comments)
    if _report_fingerprint(latest) != assessment.report_fingerprint:
        raise GuardError("author report changed before publish; retry assessment")
    if migration_approval(api, fresh) != assessment.approval_fingerprint:
        raise GuardError("maintainer approval changed before publish; retry assessment")
    from .a38_review import evaluate_review_gate

    fresh_markdown, _fresh_guard_docs = pull_markdown_and_guard_docs(
        api, assessment.repo, assessment.pr
    )
    fresh_record: dict[str, Any] = {}
    fresh_ok, fresh_reasons = evaluate_review_gate(
        api,
        repo=assessment.repo,
        number=assessment.pr,
        head=assessment.head_sha,
        base_sha=fresh.base_sha,
        author_id=fresh.author_id,
        comments=comments,
        markdown_only=fresh_markdown,
        one_review_author=one_review_for(
            resolve_trusted_guard_config(api, fresh).config,
            fresh.author_login,
        ),
        record=fresh_record,
        **review_switch,
    )
    _apply_review_record(assessment, fresh_record)
    review_changed = fresh_ok != assessment.review_ok or list(fresh_reasons) != list(
        assessment.review_reasons
    )
    if review_changed and not fresh_ok and (assessment.draft or assessment.mode == "observe"):
        _apply_review_result(assessment, fresh_ok, fresh_reasons)
    elif review_changed:
        raise GuardError("review completion changed before publish; retry assessment")
    existing = _find_own_guard_comment(comments, own_id)
    body = assessment.comment_body or build_comment_body(assessment)

    if existing is not None and existing.get("body") == body and not force:
        assessment.writes.append("comment:unchanged")
    elif existing is not None:
        cid = existing["id"]
        status, _data, _ = api.request(
            "PATCH",
            f"/repos/{assessment.repo}/issues/comments/{cid}",
            body={"body": body},
            retry=False,
        )
        if status in {401, 403}:
            raise GuardError(f"GitHub API denied ({status}) updating comment")
        if status < 200 or status >= 300:
            raise GuardError(f"comment update HTTP {status}")
        assessment.writes.append(f"comment:update:{cid}")
    else:
        # Do not update a human's forged marker; create our own comment.
        status, data, _ = api.request(
            "POST",
            f"/repos/{assessment.repo}/issues/{assessment.pr}/comments",
            body={"body": body},
            retry=False,
        )
        if status in {401, 403}:
            raise GuardError(f"GitHub API denied ({status}) creating comment")
        if status < 200 or status >= 300:
            raise GuardError(f"comment create HTTP {status}")
        new_id = data.get("id") if isinstance(data, dict) else None
        # First-write fail-fast, not proof that the token belongs to the
        # configured app. It catches a slug that does not match the token's
        # app on first contact and fails closed when it does. It is not a
        # guarantee: no single write happens on every run, so a run that only
        # updates or leaves a comment unchanged never reaches it, and a
        # PATCH response echoes the comment's original author, not the account
        # that performed the edit, so the same check on an update path would
        # detect nothing.
        created_user = data.get("user") if isinstance(data, dict) else None
        created_id = (
            created_user.get("id") if isinstance(created_user, Mapping) else None
        )
        if type(created_id) is not int or created_id != own_id:
            raise GuardError(
                f"created comment author id {created_id} does not match "
                f"acting user {own_id}"
            )
        assessment.writes.append(f"comment:create:{new_id}")

    _sync_approval_comment(api, assessment, comments, own_id)

    if assessment.mode == "observe":
        _post_status(
            assessment.observe_context or status_context_observe(assessment.base_ref),
            "success",
            assessment.description,
            require_report=True,
        )
    elif assessment.draft and not assessment.hard_fail:
        context = assessment.context or status_context_enforce(assessment.base_ref)
        if (
            _draft_docs_waiver_pass(assessment)
            and assessment.state_for_status == "success"
        ):
            _post_status(
                context,
                "success",
                assessment.description,
                require_report=False,
            )
        else:
            prev = _existing_status(api, assessment.repo, assessment.head_sha, context)
            prev_state = (prev or {}).get("state") if isinstance(prev, dict) else None
            prev_desc = (prev or {}).get("description") or ""
            hard_fail_left = prev_state == "failure" and str(prev_desc).startswith(
                "hard_fail:"
            )
            review_fail_left = prev_state == "failure" and str(prev_desc).startswith(
                "review_fail:"
            )
            stale_fail_left = (
                prev_state in {"failure", "error"}
                and assessment.ok
                and assessment.status == "pass"
            )
            if not assessment.review_ok:
                # Do not success-clear, and do not leave a prior waiver success.
                # No status at all stays omitted. hard_fail and review_fail stay
                # until the declaration is valid again.
                if prev_state == "success":
                    reason = (
                        assessment.review_reasons[0]
                        if assessment.review_reasons
                        else "review completion missing"
                    )
                    _post_status(
                        context,
                        "failure",
                        truncate_desc(f"review_fail: {reason}"),
                        require_report=False,
                    )
                else:
                    assessment.writes.append("status:skipped:draft")
            elif hard_fail_left or review_fail_left or stale_fail_left:
                # GitHub statuses are append-only per context/SHA. Clear a
                # leftover draft hard_fail or review_fail so Checks is not stuck
                # red after the violation is gone. A leftover failing or error
                # status is also cleared when the current verdict is a clean
                # pass, because then no current enforce failure exists for it
                # to represent.
                assessment.state_for_status = "success"
                _post_status(
                    context,
                    "success",
                    assessment.description
                    or truncate_desc("draft: A38 status omitted until Ready"),
                    require_report=True,
                )
            else:
                assessment.writes.append("status:skipped:draft")
    else:
        _post_status(
            assessment.context or status_context_enforce(assessment.base_ref),
            assessment.state_for_status,
            assessment.description,
            require_report=True,
        )
    return assessment


def _apply_guard_side_effects(api: GitHubApi, assessment: Assessment, *, dry_run: bool) -> None:
    """Authorize waiting CI, note manual activations, then apply Ready/Draft."""
    from .environment_approval import approve_environment_deployments
    from .pr_lifecycle import (
        note_authorized_run_results,
        note_manual_workflow_activation,
        reconcile_lifecycle,
    )
    from .workflow_approval import approve_workflow_runs
    assessment.workflow_approvals = approve_workflow_runs(api, assessment, dry_run=dry_run)
    assessment.environment_approvals = approve_environment_deployments(
        api, assessment, dry_run=dry_run
    )
    assessment.ci_results = note_authorized_run_results(api, assessment, dry_run=dry_run)
    assessment.manual_workflows = note_manual_workflow_activation(api, assessment, dry_run=dry_run)
    assessment.lifecycle = reconcile_lifecycle(api, assessment, dry_run=dry_run)


def _mutating_writes(writes: Sequence[str]) -> int:
    """Count side-effect records that prove this invocation mutated GitHub."""
    return sum(not write.endswith(":already-released") for write in writes)


def reconcile_pull(
    api: GitHubApi,
    repo: str,
    number: int,
    *,
    dry_run: bool = False,
    publish: bool = True,
    runtime_revision: str | None = None,
    runtime_env: Mapping[str, str] | None = None,
    event_actor: tuple[int, str] | None = None,
) -> Assessment:
    last_err: Exception | None = None
    snap: PullSnapshot | None = None
    for _ in range(ASSESS_RETRIES):
        assessment: Assessment | None = None
        effects_on: Assessment | None = None
        effects_from = 0
        try:
            snap = fetch_pull(api, repo, number)
            assessment = assess_pull(
                api,
                repo,
                number,
                dry_run=dry_run,
                pull=snap,
                runtime_revision=runtime_revision,
                runtime_env=runtime_env,
                event_actor=event_actor,
            )
            if dry_run or not publish or assessment.closed:
                if assessment.closed and not dry_run:
                    assessment.writes.append("skipped:closed")
                elif dry_run:
                    assessment.writes.append("dry-run")
                if not assessment.closed:
                    _apply_guard_side_effects(api, assessment, dry_run=True)
                return assessment
            published = publish_assessment(api, assessment)
            effects_on = published
            effects_from = _mutating_writes(published.writes)
            _apply_guard_side_effects(api, published, dry_run=False)
            return published
        except Exception as exc:  # noqa: BLE001 — invalidate after any publish-path failure
            # A rate limit stops the run. Do not POST a follow-up status.
            if is_rate_limit_error(exc):
                if assessment is not None:
                    setattr(exc, "completed", _completed_steps(assessment))
                    # A failing verdict the limit kept from being published
                    # is still a failure of this run.
                    if _assessment_exit_code(assessment) != 0:
                        setattr(exc, "failed_before", True)
                raise
            # Retrying after a mutation would drop it from the new report and can
            # duplicate the CI authorization record created by this invocation.
            if _is_retryable_race(exc) and (
                effects_on is None
                or _mutating_writes(effects_on.writes) == effects_from
            ):
                last_err = exc
                continue
            if publish and not dry_run and snap is not None:
                _invalidate_after_failure(api, snap)
            raise
    if publish and not dry_run and snap is not None:
        _invalidate_after_failure(api, snap)
    raise GuardError(f"assessment republish failed after retries: {last_err}")


def _invalidate_after_failure(api: GitHubApi, pull: PullSnapshot) -> None:
    """Invalidate after a real failure; a rate limit here must not hide that failure."""
    try:
        invalidate_status(api, pull)
    except RuntimeError as exc:
        if not is_rate_limit_error(exc):
            raise
        print(
            "a38-guard: could not invalidate prior status "
            f"({_rate_limit_phrase(getattr(exc, 'retry_at', None))})",
            file=sys.stderr,
        )


def invalidate_status(api: GitHubApi, pull: PullSnapshot) -> None:
    """Best-effort error status on known head; never hide the original API failure."""
    if pull.state != "open":
        return
    if pull.draft:
        return
    try:
        status, _, _ = api.request(
            "POST", f"/repos/{pull.repo}/statuses/{pull.head_sha}",
            body={"state": "error", "context": status_context_enforce(pull.base_ref),
                  "description": "A38 reconciliation failed; rerun the guard before merging."},
            retry=False,
        )
        if not 200 <= status < 300:
            print("a38-guard: could not invalidate prior status (API denied or unavailable)", file=sys.stderr)
    except RuntimeError as exc:
        if is_rate_limit_error(exc):
            raise
        if not _is_guard_error(exc):
            raise
        print("a38-guard: could not invalidate prior status (API denied or unavailable)", file=sys.stderr)


def list_open_pulls(api: GitHubApi, repo: str) -> list[int]:
    items = api.paginate(
        f"/repos/{repo}/pulls?state=open&sort=updated&direction=desc"
    )
    numbers: list[int] = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("number"), int):
            numbers.append(item["number"])
    return numbers


def event_should_ignore(
    event_name: str,
    payload: Mapping[str, Any],
    *,
    own_id: int | None,
) -> str | None:
    """Return a reason string when the event must be ignored, else None."""
    action = payload.get("action")
    if event_name == "pull_request_review":
        if action not in {"submitted", "edited", "dismissed"}:
            return "ignored unsupported review action"
        return None
    if event_name == "pull_request_target" or event_name == "pull_request":
        if action not in PR_TARGET_ACTIONS:
            return f"ignored pull_request action {action!r}"
        return None
    if event_name == "issue_comment":
        if action not in ISSUE_COMMENT_ACTIONS:
            return f"ignored issue_comment action {action!r}"
        issue = payload.get("issue") or {}
        if not isinstance(issue, Mapping) or "pull_request" not in issue:
            return "ignored issue-only comment event"
        comment = payload.get("comment") or {}
        user = comment.get("user") if isinstance(comment, Mapping) else None
        if isinstance(user, Mapping) and own_id is not None and user.get("id") == own_id:
            return "ignored own bot comment (loop prevention)"
        return None
    if event_name == "workflow_dispatch":
        return None
    if event_name == "workflow_run":
        if action != "completed":
            return f"ignored workflow_run action {action!r}"
        return None
    return f"ignored unsupported event {event_name!r}"


def extract_repo_pr_from_event(
    event_name: str, payload: Mapping[str, Any]
) -> tuple[str, int]:
    if event_name in {"pull_request_target", "pull_request", "pull_request_review"}:
        pr = payload.get("pull_request") or {}
        repo = payload.get("repository") or {}
        if not isinstance(pr, Mapping) or not isinstance(repo, Mapping):
            raise GuardError("event missing pull_request/repository")
        full = repo.get("full_name")
        number = pr.get("number")
        if not isinstance(full, str) or not isinstance(number, int):
            raise GuardError("event repo/pr invalid")
        return _validate_repo(full), number
    if event_name == "issue_comment":
        issue = payload.get("issue") or {}
        repo = payload.get("repository") or {}
        if not isinstance(issue, Mapping) or not isinstance(repo, Mapping):
            raise GuardError("issue_comment missing issue/repository")
        full = repo.get("full_name")
        number = issue.get("number")
        if not isinstance(full, str) or not isinstance(number, int):
            raise GuardError("issue_comment repo/pr invalid")
        return _validate_repo(full), number
    raise GuardError(f"cannot extract repo/pr from event {event_name}")


def _open_pull_numbers_for_commit(api: GitHubApi, repo: str, sha: str) -> list[int]:
    """Open PR numbers that contain ``sha``. Do not use event pull_requests."""
    items = api.paginate(f"/repos/{repo}/commits/{sha}/pulls")
    numbers: list[int] = []
    for item in items:
        if not isinstance(item, dict):
            raise GuardError("workflow_run pull list entry is not an object")
        state = item.get("state")
        if not isinstance(state, str):
            raise GuardError("workflow_run pull state is missing")
        if state != "open":
            continue
        number = item.get("number")
        if not isinstance(number, int):
            raise GuardError("open pull request number is not an integer")
        numbers.append(number)
    return sorted(set(numbers))


def _open_pull_numbers_for_head(
    api: GitHubApi, repo: str, head_repo: str, head_branch: str
) -> list[int]:
    """Open PR numbers whose head is ``head_repo``:``head_branch``."""
    # Author-controlled. A rejected value is ignored and never interpolated.
    try:
        _validate_repo(head_repo)
        _validate_head_branch(head_branch)
    except GuardError:
        return []
    owner = head_repo.split("/", 1)[0]
    encoded_owner = urllib.parse.quote(owner, safe="")
    encoded_branch = urllib.parse.quote(head_branch, safe="")
    items = api.paginate(
        f"/repos/{repo}/pulls?state=open&head={encoded_owner}:{encoded_branch}"
    )
    numbers: list[int] = []
    for item in items:
        if not isinstance(item, dict):
            raise GuardError("workflow_run pull list entry is not an object")
        if "state" in item and item["state"] != "open":
            continue
        number = item.get("number")
        # `bool` subclasses `int`, so `isinstance` would accept a JSON `true` here and pass it
        # on as a pull request number.
        if type(number) is not int or number <= 0:
            raise GuardError("open pull request number is not a positive integer")
        numbers.append(number)
    return sorted(set(numbers))


def _reconcile_workflow_run(
    api: GitHubApi,
    *,
    payload: Mapping[str, Any],
    repo: str | None,
    pr: int | None,
    dry_run: bool,
    publish: bool,
    runtime_revision: str | None,
    runtime_env: Mapping[str, str] | None,
) -> Assessment | dict[str, Any]:
    run = payload.get("workflow_run")
    if not isinstance(run, dict):
        raise GuardError("workflow_run event missing workflow_run")
    path = run.get("path")
    if not isinstance(path, str) or not path:
        raise GuardError("workflow_run path is missing")
    if path == GUARD_WORKFLOW_PATH:
        return {
            "ok": True,
            "status": "ignored",
            "reasons": ["ignored guard workflow completion (loop prevention)"],
            "writes": [],
            "dry_run": dry_run,
        }
    head_sha = run.get("head_sha")
    if not isinstance(head_sha, str) or HEAD_SHA_RE.fullmatch(head_sha) is None:
        raise GuardError("workflow_run head_sha is not a lowercase 40- or 64-hex SHA")
    repository = payload.get("repository")
    if not isinstance(repository, dict):
        raise GuardError("repo must be owner/name")
    event_repo = _validate_repo(repository.get("full_name"))
    if repo is not None and _validate_repo(repo) != event_repo:
        raise GuardError("event repository does not match --repo")

    # The commits endpoint names the pull request that introduced the SHA.
    # That is empty for a fork head and can be a closed pull request. The open
    # pull request is the one whose head ref is this run. Do not require the
    # pull request head to still equal head_sha: the branch may have moved,
    # and reconcile_pull re-reads live state.
    head_branch = run.get("head_branch")
    head_repository = run.get("head_repository")
    head_repo = (
        head_repository.get("full_name") if isinstance(head_repository, dict) else None
    )
    head_numbers: list[int] = []
    if (
        isinstance(head_branch, str)
        and head_branch
        and isinstance(head_repo, str)
        and head_repo
    ):
        head_numbers = _open_pull_numbers_for_head(
            api, event_repo, head_repo, head_branch
        )
    commit_numbers = _open_pull_numbers_for_commit(api, event_repo, head_sha)
    numbers = sorted(set(head_numbers + commit_numbers))
    if pr is not None:
        if pr not in numbers:
            raise GuardError("event pull request does not match --pr")
        numbers = [pr]
    if not numbers:
        return {
            "ok": True,
            "status": "ignored",
            "reasons": ["ignored workflow_run with no open pull request"],
            "writes": [],
            "dry_run": dry_run,
        }
    if len(numbers) == 1:
        return reconcile_pull(
            api,
            event_repo,
            numbers[0],
            dry_run=dry_run,
            publish=publish,
            runtime_revision=runtime_revision,
            runtime_env=runtime_env,
        )

    results: list[dict[str, Any]] = []
    all_ok = True
    n = len(numbers)
    for i, number in enumerate(numbers, start=1):
        print(
            f"a38-guard: all-open {i}/{n} PR {number}",
            file=sys.stderr,
            flush=True,
        )
        try:
            assessment = reconcile_pull(
                api,
                event_repo,
                number,
                dry_run=dry_run,
                publish=publish,
                runtime_revision=runtime_revision,
                runtime_env=runtime_env,
            )
        except Exception as exc:  # noqa: BLE001 — per-PR isolation
            if is_rate_limit_error(exc):
                _note_sweep_rate_limit(
                    exc, results, repo=event_repo, pr=number, failed_before=not all_ok
                )
                raise
            results.append({
                "ok": False, "status": "error", "repo": event_repo,
                "pr": number, "reasons": [str(exc)],
            })
            all_ok = False
            print(
                f"a38-guard: PR {number}: {exc}",
                file=sys.stderr,
                flush=True,
            )
            continue
        results.append(assessment.to_json())
        if _assessment_exit_code(assessment) != 0:
            all_ok = False
    return {
        "ok": all_ok,
        "status": "pass" if all_ok else "error",
        "repo": event_repo,
        "results": results,
        "writes": [],
        "dry_run": dry_run,
        "reasons": [],
    }


def reconcile_event(
    api: GitHubApi,
    *,
    event_name: str,
    payload: Mapping[str, Any],
    repo: str | None = None,
    pr: int | None = None,
    dry_run: bool = False,
    publish: bool = True,
    runtime_revision: str | None = None,
    runtime_env: Mapping[str, str] | None = None,
) -> Assessment | dict[str, Any]:
    if event_name == "workflow_run" and payload.get("action") == "completed":
        run = payload.get("workflow_run")
        if isinstance(run, dict) and run.get("path") == GUARD_WORKFLOW_PATH:
            return {
                "ok": True,
                "status": "ignored",
                "reasons": ["ignored guard workflow completion (loop prevention)"],
                "writes": [],
                "dry_run": dry_run,
            }

    own_id: int | None
    try:
        own_id, _ = api.resolve_own_user()
    except RuntimeError as exc:
        if is_rate_limit_error(exc):
            raise
        if not _is_guard_error(exc):
            raise
        own_id = None

    ignore = event_should_ignore(event_name, payload, own_id=own_id)
    if ignore is not None:
        return {
            "ok": True,
            "status": "ignored",
            "reasons": [ignore],
            "writes": [],
            "dry_run": dry_run,
        }

    if event_name == "workflow_dispatch":
        if not repo or pr is None:
            raise GuardError("workflow_dispatch requires --repo and --pr")
        return reconcile_pull(
            api,
            repo,
            pr,
            dry_run=dry_run,
            publish=publish,
            runtime_revision=runtime_revision,
            runtime_env=runtime_env,
        )

    if event_name == "workflow_run":
        return _reconcile_workflow_run(
            api,
            payload=payload,
            repo=repo,
            pr=pr,
            dry_run=dry_run,
            publish=publish,
            runtime_revision=runtime_revision,
            runtime_env=runtime_env,
        )

    event_repo, event_pr = extract_repo_pr_from_event(event_name, payload)
    if repo is not None and _validate_repo(repo) != event_repo:
        raise GuardError("event repository does not match --repo")
    if pr is not None and pr != event_pr:
        raise GuardError("event pull request does not match --pr")
    return reconcile_pull(
        api,
        event_repo,
        event_pr,
        dry_run=dry_run,
        publish=publish,
        runtime_revision=runtime_revision,
        runtime_env=runtime_env,
        event_actor=ready_event_actor(event_name, payload),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agent_cli.a38_guard",
        description="dfx pr guard: verify author local-CI reports against trusted base policy.",
    )
    sub = parser.add_subparsers(dest="command")

    rec = sub.add_parser("reconcile", help="Assess and optionally publish for a PR or event")
    rec.add_argument("--repo", help="owner/name")
    rec.add_argument("--pr", type=int, help="pull request number")
    rec.add_argument(
        "--event-file",
        default=None,
        help="GitHub event JSON path (default: env GITHUB_EVENT_PATH)",
    )
    rec.add_argument(
        "--event-name",
        default=None,
        help="GitHub event name (default: env GITHUB_EVENT_NAME)",
    )
    rec.add_argument(
        "--all-open",
        action="store_true",
        help="Reconcile every open PR in --repo (standalone / scheduled host)",
    )
    rec.add_argument(
        "--dry-run",
        action="store_true",
        help="Prospective JSON only; no comment/status writes",
    )
    rec.add_argument(
        "--no-publish",
        action="store_true",
        help="Assess without publishing (alias of dry-run semantics for writes)",
    )
    rec.add_argument(
        "--json",
        action="store_true",
        help="Print JSON result on stdout",
    )

    pub = sub.add_parser(
        "publish",
        help="Explicit authorization to publish an assessment JSON previously produced",
    )
    pub.add_argument("--repo", required=True)
    pub.add_argument("--pr", type=int, required=True)
    pub.add_argument(
        "--assessment-file",
        required=True,
        help="JSON file from a prior --dry-run reconcile",
    )
    pub.add_argument("--json", action="store_true")

    return parser


def _load_event(
    event_file: str | None, event_name: str | None, env: Mapping[str, str]
) -> tuple[str | None, dict[str, Any] | None]:
    path = event_file or env.get("GITHUB_EVENT_PATH") or None
    name = event_name or env.get("GITHUB_EVENT_NAME") or None
    if not path:
        return name, None
    try:
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
    except OSError as exc:
        raise GuardError(f"cannot read event file: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise GuardError(f"event file is not JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise GuardError("event file must contain a JSON object")
    return name, payload


def _log_rate_limited(retry_at: datetime | None) -> None:
    print(f"a38-guard: {_rate_limit_phrase(retry_at)}", file=sys.stderr, flush=True)


def _rate_limited_entry(
    exc: BaseException, *, repo: str | None = None, pr: int | None = None
) -> dict[str, Any]:
    retry_at = getattr(exc, "retry_at", None)
    retry_epoch = getattr(exc, "retry_epoch", None)
    completed = getattr(exc, "completed", None)
    entry: dict[str, Any] = {
        "ok": False,
        "status": "rate_limited",
        "retry_at": _retry_at_text(
            retry_at if isinstance(retry_at, datetime) else None
        ),
        "reasons": [str(exc)],
    }
    if type(retry_epoch) is int:
        entry["retry_epoch"] = retry_epoch
    if completed is not None:
        entry["completed"] = completed
    if repo is not None:
        entry["repo"] = repo
    if pr is not None:
        entry["pr"] = pr
    return entry


def _note_sweep_rate_limit(
    exc: BaseException,
    results: list[dict[str, Any]],
    *,
    repo: str,
    pr: int,
    failed_before: bool,
) -> None:
    results.append(_rate_limited_entry(exc, repo=repo, pr=pr))
    setattr(exc, "results", results)
    setattr(exc, "failed_before", getattr(exc, "failed_before", False) or failed_before)


def _emit_rate_limited(exc: BaseException, args: argparse.Namespace) -> None:
    retry_at = getattr(exc, "retry_at", None)
    retry_epoch = getattr(exc, "retry_epoch", None)
    completed = getattr(exc, "completed", None)
    results = getattr(exc, "results", None)
    retry_at = retry_at if isinstance(retry_at, datetime) else None
    _log_rate_limited(retry_at)
    payload: dict[str, Any] = {
        "ok": False,
        "status": "rate_limited",
        "retry_at": _retry_at_text(retry_at),
        "reasons": [str(exc)],
    }
    if type(retry_epoch) is int:
        payload["retry_epoch"] = retry_epoch
    if completed is not None:
        payload["completed"] = completed
    repo = getattr(args, "repo", None)
    if isinstance(results, list):
        payload["results"] = results
        if isinstance(repo, str) and repo:
            payload["repo"] = repo
    else:
        pr = getattr(args, "pr", None)
        if isinstance(repo, str) and repo:
            payload["repo"] = repo
        if type(pr) is int:
            payload["pr"] = pr
    print(json.dumps(payload, indent=2, sort_keys=True))


def _assessment_exit_code(assessment: Assessment) -> int:
    """Closed no-ops exit 0. Attribution, missing or invalid attribution patterns
    and unscannable-message hard-fails exit 1
    even on draft/observe and post a failing PR-head status in enforce. Missing
    draft reports still omit that status and exit 0. Ready enforce failure
    exits 1."""
    if assessment.closed:
        return 0
    if assessment.hard_fail:
        return 1
    return 0 if (
        assessment.ok
        or assessment.mode == "observe"
        or assessment.draft
    ) else 1


def _completed_steps(assessment: Assessment) -> dict[str, Any]:
    """Serialize work that legitimately completed before a rate-limit stop."""
    return {
        "writes": list(assessment.writes),
        "workflow_approvals": list(assessment.workflow_approvals),
        "environment_approvals": list(assessment.environment_approvals),
        "ci_results": list(assessment.ci_results),
        "manual_workflows": list(assessment.manual_workflows),
        "lifecycle": dict(assessment.lifecycle),
    }


def main(argv: Sequence[str] | None = None, *, env: MutableMapping[str, str] | None = None,
         api: GitHubApi | None = None) -> int:
    client: Any | None = None
    try:
        arguments = list(argv) if argv is not None else sys.argv[1:]
        if arguments and arguments[0].startswith("--") and arguments[0] != "--help":
            arguments.insert(0, "reconcile")
        args = build_parser().parse_args(arguments)
        environ: MutableMapping[str, str] = env if env is not None else os.environ
        if not args.command:
            build_parser().print_help()
            return 2

        try:
            client = api or GitHubApi(_token_from_env(environ))
        except RuntimeError as exc:
            if not _is_guard_error(exc):
                raise
            print(f"a38-guard: {exc}", file=sys.stderr)
            return 1

        try:
            # The hub's switch finding_classes (ADR-2294), read once per run of
            # the guard on GitHub, which builds its own client, from the switch
            # file of its own source tree (no GitHub request); a caller that
            # hands in its client keeps it off (``finding_classes_of``).
            _finding_classes[0] = api is None and finding_classes_of()
            return _run(args, environ, client)
        except RuntimeError as exc:
            if is_rate_limit_error(exc):
                _emit_rate_limited(exc, args)
                # The limit itself is not a failure; an earlier real failure
                # in the same run still is.
                return 1 if getattr(exc, "failed_before", False) else 0
            if not _is_guard_error(exc):
                raise
            print(f"a38-guard: {exc}", file=sys.stderr)
            return 1
    finally:
        _print_api_cost(client)


def _annotate_attribution_patterns() -> None:
    """One Actions error annotation per run when the attribution scan cannot run.

    Each assessed pull request still gets its own hard-fail reason; the exit
    code is unchanged. Written to stderr so stdout stays JSON.
    """
    try:
        attribution_patterns_from_env()
    except AttributionPatternsError as exc:
        message = (
            str(exc).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        )
        print(f"::error title=dfx pr guard::{message}", file=sys.stderr, flush=True)


def _run(
    args: argparse.Namespace,
    environ: MutableMapping[str, str],
    client: GitHubApi,
) -> int:
    _annotate_attribution_patterns()
    try:
        if args.command == "reconcile":
            dry = bool(args.dry_run or args.no_publish)
            publish = not dry
            if args.all_open:
                if not args.repo:
                    raise GuardError("--all-open requires --repo")
                results = []
                exit_codes = []
                try:
                    numbers = list_open_pulls(client, _validate_repo(args.repo))
                except RuntimeError as exc:
                    if not is_rate_limit_error(exc):
                        raise
                    setattr(exc, "results", results)
                    raise
                n = len(numbers)
                budget_stop = None
                for i, number in enumerate(numbers, start=1):
                    budget = _sweep_budget_low(client)
                    if budget is not None:
                        remaining, limit = budget
                        skipped = numbers[i - 1 :]
                        print(
                            "a38-guard: all-open budget stop before "
                            f"{i}/{n} PR {number}: remaining={remaining} limit={limit}",
                            file=sys.stderr,
                            flush=True,
                        )
                        budget_stop = {
                            "remaining": remaining,
                            "limit": limit,
                            "skipped": skipped,
                        }
                        break
                    print(
                        f"a38-guard: all-open {i}/{n} PR {number}",
                        file=sys.stderr,
                        flush=True,
                    )
                    try:
                        assessment = reconcile_pull(
                            client,
                            args.repo,
                            number,
                            dry_run=dry,
                            publish=publish,
                            runtime_env=environ,
                        )
                    except Exception as exc:  # noqa: BLE001 — per-PR isolation
                        if is_rate_limit_error(exc):
                            _note_sweep_rate_limit(
                                exc,
                                results,
                                repo=args.repo,
                                pr=number,
                                failed_before=any(exit_codes),
                            )
                            raise
                        results.append({
                            "ok": False, "status": "error", "repo": args.repo,
                            "pr": number, "reasons": [str(exc)],
                        })
                        exit_codes.append(1)
                        print(
                            f"a38-guard: PR {number}: {exc}",
                            file=sys.stderr,
                            flush=True,
                        )
                        continue
                    results.append(assessment.to_json())
                    exit_codes.append(_assessment_exit_code(assessment))
                if budget_stop is None:
                    budget = _sweep_budget_low(client)
                    if budget is not None:
                        remaining, limit = budget
                        print(
                            "a38-guard: all-open budget stop before held run "
                            f"drain: remaining={remaining} limit={limit}",
                            file=sys.stderr,
                            flush=True,
                        )
                        budget_stop = {
                            "remaining": remaining,
                            "limit": limit,
                            "skipped": [],
                        }
                if budget_stop is not None:
                    drain = {"skipped": "budget"}
                else:
                    from .held_run_drain import drain_held_runs
                    # A maintenance pass that cannot delete must not turn the guard
                    # red for every pull request in the sweep.
                    try:
                        drain = drain_held_runs(
                            client, _validate_repo(args.repo), dry_run=dry
                        )
                    except RuntimeError as exc:
                        if is_rate_limit_error(exc):
                            setattr(exc, "results", results)
                            setattr(
                                exc,
                                "failed_before",
                                getattr(exc, "failed_before", False) or any(exit_codes),
                            )
                            raise
                        if not _is_guard_error(exc):
                            raise
                        print(
                            f"a38-guard: held run drain: {exc}",
                            file=sys.stderr,
                            flush=True,
                        )
                        drain = {"error": str(exc)}
                output = {"results": results, "held_run_drain": drain}
                if budget_stop is not None:
                    output["budget_stop"] = budget_stop
                print(json.dumps(output, indent=2, sort_keys=True))
                # Fail the process if any enforce assessment failed.
                return 1 if any(exit_codes) else 0

            event_name, payload = _load_event(args.event_file, args.event_name, environ)
            if payload is not None:
                if not event_name:
                    raise GuardError("event name required with event file")
                result = reconcile_event(
                    client,
                    event_name=event_name,
                    payload=payload,
                    repo=args.repo,
                    pr=args.pr,
                    dry_run=dry,
                    publish=publish,
                    runtime_env=environ,
                )
                out = result.to_json() if isinstance(result, Assessment) else result
                print(json.dumps(out, indent=2, sort_keys=True))
                if isinstance(result, Assessment):
                    return _assessment_exit_code(result)
                if isinstance(result, dict) and result.get("ok") is False:
                    return 1
                return 0

            if not args.repo or args.pr is None:
                raise GuardError("reconcile requires --repo and --pr, or an event file")
            assessment = reconcile_pull(
                client,
                args.repo,
                args.pr,
                dry_run=dry,
                publish=publish,
                runtime_env=environ,
            )
            print(json.dumps(assessment.to_json(), indent=2, sort_keys=True))
            return _assessment_exit_code(assessment)

        if args.command == "publish":
            # Explicit authorization command: publish using the token for a stored assessment.
            with open(args.assessment_file, encoding="utf-8") as fh:
                raw = json.load(fh)
            if not isinstance(raw, dict):
                raise GuardError("assessment file must be a JSON object")
            # Re-assess live (never trust stale dry-run ok for enforce publish).
            assessment = reconcile_pull(
                client,
                args.repo,
                args.pr,
                dry_run=False,
                publish=True,
                runtime_env=environ,
            )
            print(json.dumps(assessment.to_json(), indent=2, sort_keys=True))
            return _assessment_exit_code(assessment)

        raise GuardError(f"unknown command {args.command}")
    except RuntimeError as exc:
        if is_rate_limit_error(exc):
            raise
        if not _is_guard_error(exc):
            raise
        print(f"a38-guard: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
