"""The GitHub App as company identity (ADR-681 section 2) and the App JWT of the CI controller (spec 16 section 18.4).

**JWT.** `app_jwt(issuer, key_pem, now)` signs a short App JWT: RS256 with the App's RSA private key (PEM), `iat` 60 s
back for clock skew, `exp` 9 minutes ahead (GitHub allows at most 10), `iss` the App's client ID when the record names
one, else its App ID as text (`App.issuer`). The CI controller (`agent_runner.ci.github`, `agent_runner.ci.setup`) and
the company identity share it, and `mint` exchanges a JWT for an installation token.

**The App form of a `github` record** (`contracts/credentials/github.json#/$defs/app_form`): `source: "app"`, `login`
`<slug>[bot]`, `user_id` of the bot user, `scopes` `[]`, `created_at`, optional `name`, `app {app_id, client_id?, slug,
private_key, installations[{id, account}]}`; no other field (no `token`, no `signing_key`). `app_of(body)` reads it:
None for any other body and for every body the schema refuses (`tests/platform/contracts/test_github_app_form.py`
runs every case of the contract through both); only a record owned by an organization may use it
(`identity.company_app`).

**Installation tokens** (`AppTokens`, one per daemon on its `GitHubSettings`, `tokens_for`, kept in memory only and
never written, logged or passed on):

- the installation of a repository: the record's `installations` entry of the repository's owner (case-insensitive
  login), else `GET /repos/{owner}/{name}/installation` with the JWT; its granted `permissions` come with that answer,
  or from `GET /app/installations/{id}` for a listed installation. A repository the App is not installed on
  (`404` of `GET /repos/{owner}/{name}/installation`, `AppTokens.located`, and nothing else) is `NotInstalled`, which
  the executors answer `repo_not_accessible` with the next step "install the App on the repository" (`ops`). Both are
  kept for `INSTALLATION_TTL_S`.
- the token per **(installation, repository, permission set)**: `POST /app/installations/{id}/access_tokens` with
  `repositories: [<name>]` and `permissions` - the permissions the operation's type needs (`wanted`, ADR-681 section 2)
  narrowed to what the installation grants (`narrowed`: a level the installation lacks is left out, so GitHub's own
  `403 Resource not accessible by integration` names the missing right instead of a refused minting). It is renewed
  `TOKEN_MARGIN_S` (5 minutes) before its `expires_at`; a `401` of a request drops it (`AppTokens.drop`). GitHub's
  refusals of a mint are told apart (`refusal`): the installation is gone or does not reach the repository (`404`, or
  `422` "... not accessible to the parent installation") or does not grant the permissions (`422` "... not granted to
  this installation"); either drops the kept installation and permissions (`AppTokens.forget`) and the mint is tried
  once more with fresh ones. Neither the first refusal nor a `404` of a listed installation says that the App is not
  installed: the record may name an outdated installation, and GitHub refuses the former name of a renamed repository
  the same way. So GitHub is asked for the repository's installation first (`AppTokens.located`, on this failure path
  only): another installation is used, a redirect is a renamed repository (`GitHubError.moved`, `reach.renamed`), any
  other failure is passed on, and an installation GitHub names but mints no token for is a failure of the moment
  (`contradicted`).
- a use without a repository takes the first installation of the record, else the first of `GET /app/installations`,
  with `metadata: read` alone and no repository narrowing (`GET /installation/repositories` needs no other
  permission); `github.list_repositories` reads every installation
  (`AppTokens.every`: the record's `installations` and `GET /app/installations`, once each) with such a token of each
  (`ops.app_installation_lists`).
- uses of one token key wait for each other while it is minted (`AppTokens.locks`, one lock per key); no other use
  waits, so a mint for one repository never holds up another.
- every token of one key keeps its answers under that key (`Grant.cache_key`, `quota.installation_key`; ADR-809
  section 1): the token renewed after an hour, or minted again after a `401`, finds what the one before kept without
  a request (objects named by their SHA, fresh answers); its first conditional read is counted, because
  GitHub's `ETag` follows the token.

**Read token** (ADR-1052 section 1; `AppTokens.reader`, `READER_TYPE`): every client of an App for a repository reads
(`GET`, a GraphQL query, a download) with one more token of that installation and repository whose permissions are
every repository permission an operation type reads with (`READ_ALL`, at `read`), narrowed to what the installation
grants - never an organization permission (`ORGANIZATION`: `repositories: [<name>]` does not narrow it), never a
write-only one and never the Actions variables only `github.approval_gate` reads (`OWN_READS`, `shared`). Its writes
go with the operation's own token, which stays exactly as narrow as before. So every operation type of one installation
and repository reads with one permission set: one key of kept answers (`quota.installation_key`), one `ETag` per answer,
one fresh window and one read on its way, instead of one each per operation type - the response cache of ADR-809
section 1 per installation and repository, without giving an answer to a token GitHub would give another one: every
read token of one key holds exactly the same permissions on exactly the same repository. Security: the read token
holds no write permission at all; it reads no more than the installation already lets the daemon read with a token it
mints for any operation type (the daemon holds the App's key and mints every such token itself); it holds only
repository permissions, so it reaches the one repository and nothing of the organization; a write of an operation
never gains a permission. The read token is not used for a scope without repository nor for a scope that would read
beyond `READ_ALL` (`github.approval_gate` with its Actions variables reads with its own token, as before).

**The operation's scope.** Which repository and which permissions a client of an App record needs comes from the
operation it is opened for (`scope_of`: the operation's type and the `repo` of its parameters): every client of an
operation is opened with it (`ops.identity_client`, `ops.actor_client`, `ops.client_of(..., operation=...)`), in the
pre-check and in the executor alike, and the token is minted when the client is opened. A request of such a client to
another repository than the scope's is refused by GitHub like any request the token does not reach. Each type asks
for exactly the permissions of the endpoints its path calls (`WANTED`), as GitHub enforces them on a private repository
(a public one answers every read to any token, so a missing read permission shows only there); a draft change of
`github.update_pull_request` also writes `contents` (`writes_of`, `DRAFT`). Every write of the App that brings a change
below `.github/workflows/` widens the scope by `workflows: write` (`widened`, `EXTRA`, `ops.widened_client`): a push,
a new branch and the forced move of `github.rebase`, each decided from the commits between the ref's old and new tip and
from the new tip's workflow files against the default branch's, which GitHub compares as well: a branch behind a
workflow change of the default branch needs it for every move (`push.workflows_between`); a `github.commit` whose tree
entries reach there (`touches_workflows`, decided by its pre-check) and each replayed tree of `github.rebase` that does
(`rebase._upload`): GitHub gates both the move of such a ref and `POST /git/trees` with such an entry (`403
Resource not accessible by integration` without it). A commit or tree whose entries stay outside, and every other type,
never asks for it.

What a token lacks of what its operation asked for (`lacking`: a permission the installation does not grant, or grants
at a lower level) is kept on its grant and its client (`Grant.lacking`, `GitHubClient.app_lacking`), so a `403
Resource not accessible by integration` names the missing permission (`reach.permission_refusal`) instead of the
installation.
"""

from __future__ import annotations

import asyncio
import functools
import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agent_runner.github import quota
from agent_runner.github.app_form import (
    ACCOUNT_RE,
    CLIENT_ID_RE,
    JWT_AHEAD_S,
    JWT_BACK_S,
    PEM_RE,
    SLUG_RE,
    SOURCE,
    App,
    app_jwt,
    app_of,
    is_app,
)
from agent_runner.github.app_form import positive as _positive
from agent_runner.github.client import GitHubClient, GitHubError, GitHubResponse

# The record form and the JWT live in the leaf `app_form` (what the agent tool in the image imports); the runner reads
# them here as before.
__all__ = [
    "ACCOUNT_RE",
    "CLIENT_ID_RE",
    "JWT_AHEAD_S",
    "JWT_BACK_S",
    "PEM_RE",
    "SLUG_RE",
    "SOURCE",
    "App",
    "app_jwt",
    "app_of",
    "is_app",
]

TOKEN_MARGIN_S = 300.0
INSTALLATION_TTL_S = 3600.0
BOT_RE = re.compile(r"^([a-z0-9][a-z0-9-]{0,33})\[bot\]$")
REPO_RE = re.compile(r"^([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})$")
LEVELS = {"read": 1, "write": 2, "admin": 3}
WORKFLOWS = ".github/workflows/"
"""A change below this directory needs `workflows: write` (`widened`)."""


def touches_workflows(paths: Iterable[str]) -> bool:
    """Whether one of `paths` lies below `.github/workflows/` (`WORKFLOWS`): writing it needs `workflows: write`."""
    return any(path.startswith(WORKFLOWS) for path in paths)


META: Mapping[str, str] = {"metadata": "read"}
"""Every token: `GET /repos/{r}` of each pre-check; alone for a token without repository (`GET /installation/...`)."""
CONTENTS = {**META, "contents": "read"}
PULLS = {**META, "pull_requests": "read"}
ISSUES = {**META, "issues": "read"}
CHECKS = {**META, "checks": "read", "statuses": "read"}
READ: Mapping[str, str] = {**CONTENTS, "pull_requests": "read"}
"""Contents and pull requests read: the base of the approval gate's permissions (`github.approval_gate`)."""
BRANCH = {**META, "contents": "write"}
ON_BRANCH: Mapping[str, str] = {**BRANCH, "pull_requests": "read"}
"""A write of a pull request's branch that reads the pull request first (`GET /pulls/{n}`): GitHub refuses that read to
an installation token without `pull_requests` on a private repository, also when it holds `contents` (the refusal of
`github.merge_base` on a private repository of a second organization; a public repository answers it to every token)."""
EITHER: Mapping[str, str] = {**META, "issues": "write", "pull_requests": "write"}
"""A write to an issue number, which may name an issue or a pull request: GitHub asks `issues: write` for an issue
and `pull_requests: write` for a pull request (`issues: write` alone is refused there). Which one it is would need a
read before the token, with a permission of its own and a mint more per write, so both are asked (ADR-681 section
2): a comment, and `github.update_issue`, which closes or reopens a pull request's number as well."""
ON_PULL: Mapping[str, str] = {**META, "pull_requests": "write"}
"""An A38 review comment (`REVIEW`): the A38 guard counts it only on a pull request, so `issues` is not asked."""
DRAFT = frozenset({"contents"})
"""What a draft change of `github.update_pull_request` also writes (`writes_of`): GitHub refuses the GraphQL mutation
`convertPullRequestToDraft` to an installation token without `contents: write` (`FORBIDDEN`, "Resource not accessible
by integration"), also when it holds `pull_requests: write`. A runner writes no Ready (WP-29b of ADR-1932, ADR-1939):
the hub marks a draft ready with its own writer."""
WANTED: Mapping[str, Mapping[str, str]] = {
    # exactly the endpoints the type's path calls, pre-check included (ADR-681 section 2; GitHub's "Permissions
    # required for GitHub Apps", as GitHub enforces them on a private repository); a type not named here gets `META`.
    # Git refs, commits, trees, blobs, compare, contents, tarball, upload-pack: `contents`; `GET /pulls/{n}`, the list
    # of pull requests, their files, commits, reviews and review threads: `pull_requests`; issues: `issues` (an issue
    # number that is a pull request: `pull_requests`); check runs: `checks`; the combined status: `statuses`. What
    # parameters or the merge's gates add is read (`scope_of`), what a draft change adds is written (`writes_of`).
    **dict.fromkeys(("github.create_branch", "github.commit", "github.push", "github.rebase"), BRANCH),
    "github.merge_base": ON_BRANCH,  # the pull request's head and base (`GET /pulls/{n}`), then git objects
    # the pre-check's GET /pulls/{n} and contents (the pull request text rule, the migration declaration); the gates'
    # reads come from the settings (`reading`). Since ADR-1905 the device writes no merge (`merge_answer`): read only
    "github.merge": {**META, "contents": "read", "pull_requests": "read"},
    "github.create_pull_request": {**META, "pull_requests": "write"},  # with a body also CONTRIBUTING (`TEXT`)
    # labels: PATCH /issues/{n} of a pull request; a draft change also `contents: write` (`DRAFT`)
    "github.update_pull_request": {**META, "pull_requests": "write"},
    # POST /issues/{n}/comments: GitHub decides by `issues` on an issue and by `pull_requests` on a pull request, so
    # both (`EITHER`); an A38 review comment is always on a pull request (`wanted`)
    "github.comment": EITHER,
    "github.create_issue": {**META, "issues": "write"},
    # GET and PATCH /issues/{n}: on a pull request's number GitHub decides by `pull_requests` (its state alone)
    "github.update_issue": EITHER,
    # the label `ci` the company App writes on a pull request for an author who may not (`labeller.LABEL_TYPE`):
    # POST/DELETE /issues/{n}/labels of a pull request; the gate's dispatch widens it by `GATE` (`actions` write)
    "github.label": ON_PULL,
    "github.list_issues": ISSUES,
    "github.get_issue": {**ISSUES, "pull_requests": "read"},  # GET /issues/{n} of a pull request's number
    **dict.fromkeys(("github.get_pull_request", "github.list_pull_requests", "github.list_reviews"), PULLS),
    "github.list_commits": PULLS,
    "github.get_checks": CHECKS,
    # the runs, jobs and logs of GitHub Actions; a pull request's head or a ref's commit adds a read (`ACTIONS_HEAD`)
    "github.get_job_logs": {**META, "actions": "read"},
    # the run, the task's pull requests (`GET /pulls/{n}`) and the re-run
    "github.rerun": {**META, "actions": "write", "pull_requests": "read"},
    # auto-merge's start of the CI gate of a head without light checks (ADR-695, owner decision of 2026-12-14): the
    # pull request's head (`GET /pulls/{n}`) and `POST /actions/workflows/{workflow}/dispatches`
    "github.ci_dispatch": {**META, "actions": "write", "pull_requests": "read"},
    # the task's pull requests (`GET /pulls/{n}`), the workflow file on the head (`GET /contents/...`), the comparisons
    # with the default branch (`GET /compare/...`), the branch's tip (`GET /git/ref/...`), the dispatch, its run and a
    # cancel
    "github.workflow_dispatch": {**META, "actions": "write", "contents": "read", "pull_requests": "read"},
    "github.checkout": CONTENTS,
    "github.bundle": CONTENTS,
    # the approving review of a release (`release_review`, ADR-1821 section 7): `POST /pulls/{n}/reviews` asks for
    # `pull_requests: write`; GitHub counts an approval for a ruleset only from a token that may write `contents`
    "github.release_review": {**BRANCH, "pull_requests": "write"},
    "github.read_pulls": PULLS,  # the background readers (`ops.READ_*`)
    "github.read_contents": {**CONTENTS, "pull_requests": "read"},  # `GET /pulls/{n}` and a git ref of the watches
    "github.read_refs": CONTENTS,  # a git ref alone: an upstream's tip
    # the approval gate (ADR-871): the pull request, its files, comments, commits and review threads, the trusted
    # `pr-guard.json` and override, the head's checks and status; its own check run and the approval of held runs
    "github.approval_gate": {
        **READ,
        "checks": "write",
        "statuses": "read",
        "actions": "write",
        # the guard's attribution patterns for the gate's own A38 assessment (the repository's or the organization's
        # Actions variable)
        "actions_variables": "read",
        "organization_actions_variables": "read",
    },
}
READER_TYPE = "github.read"
"""The type of the read token of a repository (`AppTokens.reader`): no operation of this type exists, only the token
every client of an App for that repository reads with (module docstring, "Read token")."""
WRITE_ONLY = frozenset({"workflows"})
"""Permissions GitHub knows only at `write` (no `GET` needs them): never part of the read token."""
ORGANIZATION = "organization_"
"""The prefix of GitHub's organization permissions: they reach the whole organization, and `repositories: [<name>]`
of a mint does not narrow them, so the read token of one repository never holds one (`READ_ALL`)."""
OWN_READS = frozenset({"actions_variables"})
"""Repository permissions only one operation type reads and the shared reads never need: the Actions variables, which
only `github.approval_gate` reads (the guard's attribution patterns). They stay with that type's own token, never in the
read token (`READ_ALL`)."""
ACTIONS_HEAD = {"number": frozenset({"pull_requests"}), "ref": frozenset({"contents"})}
"""What `github.get_job_logs` also reads for the commit whose runs it lists (`scope_of`): the head of pull request
`number` (`GET /pulls/{n}`) or the commit `ref` names (`GET /commits/{ref}`); a `run_id` adds nothing."""
BRIEF = frozenset({"checks", "statuses"})
"""What a brief `github.get_pull_request` (`brief` true, or absent without `body_offset`: `brief_read`) also reads
(the head's check runs and status, `scope_of`)."""
TEXT = frozenset({"contents"})
"""What a pull request's body also reads: the base's `CONTRIBUTING.md` of the comment gate (`scope_of`)."""
REVIEW = frozenset({"contents", "pull_requests"})
"""What an A38 review comment or local CI report also reads: the A38 guard's pull request, review threads, reviews,
comments, files, commits, compare, `REVIEW.md` and `.github/a38.json` (`scope_of`, `comments.comment`, `a38_report`)."""
GATE = frozenset({"actions"})
"""What labels of `github.update_pull_request` that name `ci` also write (`writes_of`): the dispatch of the gate of the
light checks (`POST /actions/workflows/{id}/dispatches`, `pull_update.start_gate`, ADR-1145), which GitHub refuses to
an installation token without `actions: write`."""


def shared(names: Iterable[str]) -> frozenset[str]:
    """`names` without what the read token never holds: the write-only permissions (`WRITE_ONLY`), every organization
    permission (`ORGANIZATION`) and the reads of one type alone (`OWN_READS`)."""
    return frozenset(name for name in names if not name.startswith(ORGANIZATION)) - WRITE_ONLY - OWN_READS


READ_ALL: frozenset[str] = shared(
    frozenset(name for wants in WANTED.values() for name in wants)
    | BRIEF
    | TEXT
    | REVIEW
    | frozenset().union(*ACTIONS_HEAD.values())
)
"""Every repository permission an operation type reads with (`WANTED`, `BRIEF`, `TEXT`, `REVIEW`, `ACTIONS_HEAD`),
without the write-only ones, the organization permissions and the reads of one type alone (`shared`): the read token of
a repository holds each of them at `read`, as far as the installation grants it (`AppTokens.reader`, module docstring
"Read token"). A type that asks for one of the left-out permissions (`github.approval_gate`) reads with its own
token."""
READER: Mapping[str, str] = dict.fromkeys(sorted(READ_ALL), "read")
"""What the read token of a repository asks for (`wanted` of `READER_TYPE`)."""


class NotInstalled(Exception):
    """The App (`slug`) is not installed on the repository (or its installation does not reach it)."""

    def __init__(self, repo: str, slug: str) -> None:
        super().__init__(repo)
        self.repo = repo
        self.slug = slug


class AppKeyInvalid(Exception):
    """The record's private key is not an RSA key in PEM."""


def expiry(answer: GitHubResponse) -> tuple[str, float]:
    """`token` and `expires_at` (as epoch seconds) of an access-token answer; `invalid_response` otherwise."""
    data = answer.data
    token, expires = (data.get("token"), data.get("expires_at")) if isinstance(data, dict) else (None, None)
    if not isinstance(token, str) or not token or not isinstance(expires, str):
        raise GitHubError("invalid_response", status=answer.status)
    try:
        until = datetime.fromisoformat(expires.replace("Z", "+00:00")).timestamp()
    except ValueError:
        raise GitHubError("invalid_response", status=answer.status) from None
    return token, until


async def mint(
    client: GitHubClient,
    installation_id: int,
    *,
    repositories: list[str] | None = None,
    permissions: Mapping[str, str] | None = None,
) -> tuple[str, float]:
    """An installation token of `installation_id` (the client carries the App JWT), optionally narrowed to named
    repositories (names without owner) and permissions: `(token, expires as epoch seconds)`."""
    body: dict[str, object] | None = None
    if repositories is not None or permissions is not None:
        body = {}
        if repositories is not None:
            body["repositories"] = list(repositories)
        if permissions is not None:
            body["permissions"] = dict(permissions)
    answer = await client.request("POST", f"/app/installations/{installation_id}/access_tokens", body=body)
    return expiry(answer)


def wanted(
    op_type: str | None, extra: frozenset[str] = frozenset(), reads: frozenset[str] = frozenset()
) -> dict[str, str]:
    """The permissions an operation type needs (`WANTED`, else `META`; `ON_PULL` for an A38 review comment, `READER`
    for the read token of `READER_TYPE`), `reads` at `read` and `extra` at `write`."""
    review = op_type == "github.comment" and reads >= REVIEW
    found = dict(ON_PULL if review else READER if op_type == READER_TYPE else WANTED.get(op_type or "", META))
    for name in reads:
        found.setdefault(name, "read")
    for name in extra:
        found[name] = "write"
    return found


def narrowed(wants: Mapping[str, str], granted: Mapping[str, Any]) -> dict[str, str]:
    """`wants` at the level the installation grants at most (module docstring); a permission the installation does
    not grant is left out, a lower grant is asked at its level."""
    found: dict[str, str] = {}
    for name, level in sorted(wants.items()):
        given = granted.get(name)
        if not isinstance(given, str) or given not in LEVELS:
            continue
        found[name] = level if LEVELS[given] >= LEVELS[level] else given
    return found


def lacking(wants: Mapping[str, str], held: Mapping[str, str]) -> tuple[str, ...]:
    """What a token holding `held` lacks of `wants`, as `name: level` sorted by name: every permission it does not
    hold, or holds at a lower level (`narrowed` left it out or lowered it)."""
    return tuple(
        f"{name}: {level}" for name, level in sorted(wants.items()) if LEVELS.get(held.get(name, ""), 0) < LEVELS[level]
    )


def may_write(granted: Mapping[str, Any]) -> bool:
    """The installation's permissions include `contents: write` (FIX-03: the App may write the repository)."""
    return granted.get("contents") in ("write", "admin")


def may_operate(granted: Mapping[str, Any], scope: Scope) -> bool:
    """The installation's permissions include `contents: write` and everything the operation of `scope` writes: a token
    that lacks one of them would fail only at GitHub, after the operation was taken."""
    wants = {name: level for name, level in wanted(scope.type, scope.extra).items() if level == "write"}
    return may_write(granted) and not lacking(wants, narrowed(wants, granted))


@dataclass(frozen=True)
class Scope:
    """What the running operation needs of an App client: its type, its repository (`owner/name`), the permissions a
    ref move that brings a change below `.github/workflows/`, or differs there from the default branch, widens it by
    (`workflows`, `widened`) and what its parameters and the running block add to read (`reads_of`, `READING`)."""

    type: str | None
    repo: str | None
    extra: frozenset[str] = frozenset()
    reads: frozenset[str] = frozenset()


EXTRA: ContextVar[frozenset[str]] = ContextVar("github_app_extra", default=frozenset())
"""The permissions the running block widens the scope by (`widened`)."""
READING: ContextVar[frozenset[str]] = ContextVar("github_app_reading", default=frozenset())
"""The permissions the running block also reads (`reading`: the gates of `github.merge`)."""


def brief_read(params: Mapping[str, Any]) -> bool:
    """`github.get_pull_request` answers brief: `brief` true, or neither `brief` nor `body_offset` given (a
    `body_offset` asks for the full answer; `brief` true with it is refused by the formal checks). The one rule of the
    executor (`pulls.get_pull_request`) and of the token's scope (`reads_of`)."""
    return params.get("brief") is True or ("brief" not in params and "body_offset" not in params)


def reads_of(op_type: object, params: Mapping[str, Any]) -> frozenset[str]:
    """What the parameters add to read: `BRIEF` for a brief `github.get_pull_request`, `TEXT` for a pull request's
    body (the comment gate reads `CONTRIBUTING.md`), `REVIEW` for a comment the A38 guard checks (`text_rules.kind`:
    a review record or a local CI report, `comments.comment`),
    `ACTIONS_HEAD` for the commit of `github.get_job_logs`."""
    from agent_runner.github import text_rules  # noqa: PLC0415 - text_rules is a leaf, app is imported early

    if op_type == "github.get_pull_request" and brief_read(params):
        return BRIEF
    if op_type == "github.get_job_logs":
        return frozenset().union(*(reads for name, reads in ACTIONS_HEAD.items() if name in params))
    if op_type in ("github.create_pull_request", "github.update_pull_request") and isinstance(params.get("body"), str):
        return TEXT
    body = params.get("body")
    if op_type == "github.comment" and isinstance(body, str):
        found = text_rules.kind(body, a38_review=params.get("a38_review") is True)
        return REVIEW if found in (text_rules.REVIEW, text_rules.REPORT) else frozenset()
    return frozenset()


def writes_of(op_type: object, params: Mapping[str, Any]) -> frozenset[str]:
    """What the parameters add to write: `DRAFT` for `draft` true of `github.update_pull_request` (the device turns a
    pull request into a draft; `draft` false is the hub's Ready since WP-29b, ADR-1939, and the device writes nothing
    for it), `GATE` for labels of it that name `ci` (the dispatch of the gate, `pull_update.start_gate`)."""
    from agent_runner.github.label_names import has_ci  # noqa: PLC0415 - app is imported early

    if op_type != "github.update_pull_request":
        return frozenset()
    found = DRAFT if params.get("draft") is True else frozenset()
    return found | GATE if has_ci(params.get("labels")) else found


def scope_of(operation: Any) -> Scope:
    """The scope of the operation a client is opened for: its type and the `repo` of its parameters (None when it
    names none or none in the form `owner/name`), widened by `EXTRA` and what its parameters add to write
    (`writes_of`), with what its parameters (`reads_of`) and the running block (`READING`) add to read. An operation
    without type gets `META`."""
    op_type, params = getattr(operation, "type", None), getattr(operation, "params", None)
    found = params if isinstance(params, Mapping) else {}
    repo = found.get("repo")
    return Scope(
        op_type if isinstance(op_type, str) else None,
        repo if isinstance(repo, str) and REPO_RE.fullmatch(repo) else None,
        EXTRA.get() | writes_of(op_type, found),
        reads_of(op_type, found) | READING.get(),
    )


@contextmanager
def reading(*names: str) -> Iterator[None]:
    """Let the clients opened in the block also read `names` (the gates of `github.merge`, `merge.gate_reads`)."""
    token = READING.set(READING.get() | frozenset(names))
    try:
        yield
    finally:
        READING.reset(token)


@contextmanager
def widened(*names: str) -> Iterator[None]:
    """Widen the scope of the clients opened in the block by `write` permissions (`workflows` for a ref move that
    brings a change below `.github/workflows/` or differs there from the default branch, module docstring)."""
    token = EXTRA.set(EXTRA.get() | frozenset(names))
    try:
        yield
    finally:
        EXTRA.reset(token)


@dataclass(frozen=True)
class Grant:
    """An installation token for one use: the installation, the token, its expiry and the permissions it holds."""

    installation_id: int
    token: str
    expires: float
    permissions: Mapping[str, str] = field(default_factory=dict)
    cache_key: str | None = None
    """The key of the token's kept answers (`quota.installation_key`: the App, the installation, the repository the
    token is narrowed to and its permissions, ADR-809 section 1), shared by every token minted for the same key."""
    lacking: tuple[str, ...] = ()
    """What the token lacks of what the scope asked for (`lacking`): the installation does not grant it."""


TokenKey = tuple[int, int, str | None, tuple[tuple[str, str], ...]]
"""App, installation, repository name (None: not narrowed) and permissions of an installation token."""


@dataclass
class AppTokens:
    """The installation tokens and installations of every App record of the daemon (module docstring)."""

    tokens: dict[TokenKey, tuple[str, float]] = field(default_factory=dict)
    repos: dict[tuple[int, str], tuple[int, dict[str, Any], float]] = field(default_factory=dict)
    granted: dict[tuple[int, int], tuple[dict[str, Any], float]] = field(default_factory=dict)
    locks: dict[TokenKey, asyncio.Lock] = field(default_factory=dict)
    """One lock per token key: two uses of one key mint once, a mint for one repository never waits for another."""

    def drop(self, token: str) -> None:
        """Forget a token GitHub refused (`401`)."""
        for key in [key for key, (value, _until) in self.tokens.items() if value == token]:
            del self.tokens[key]

    async def installation(self, jwt: GitHubClient, app: App, repo: str, now: float) -> tuple[int, dict[str, Any]]:
        """The installation of a repository and its granted permissions (module docstring)."""
        cached = self._kept(app, repo, now)
        if cached is not None:
            return cached
        listed = app.installation_of(repo.split("/", 1)[0])
        if listed is not None:
            try:
                return listed, await self._granted(jwt, app, listed, now)
            except GitHubError as error:
                if error.kind != "not_found":
                    raise
            # the installation the record names is gone: GitHub says whether another one took its place
        return await self.located(jwt, app, repo, now)

    def _kept(self, app: App, repo: str, now: float) -> tuple[int, dict[str, Any]] | None:
        """What GitHub named for the repository itself (`located`), while it is kept."""
        cached = self.repos.get((app.app_id, repo.lower()))
        return None if cached is None or cached[2] <= now else (cached[0], cached[1])

    async def reached(self, jwt: GitHubClient, app: App, repo: str, now: float) -> tuple[int, dict[str, Any]]:
        """The installation that reaches `repo` and its permissions, never the one the record names for the owner: an
        installation on selected repositories may leave this one out, and then GitHub answers `NotInstalled`."""
        return self._kept(app, repo, now) or await self.located(jwt, app, repo, now)

    async def located(self, jwt: GitHubClient, app: App, repo: str, now: float) -> tuple[int, dict[str, Any]]:
        """The installation GitHub itself names for `repo` and its permissions, both kept: the only source of
        `NotInstalled` of these tokens (GitHub's `404`); beside them only `ops.write_client`, which reads nothing at
        GitHub, raises it. Any other failure is passed on, also the redirect of a renamed repository
        (`GitHubError.moved`)."""
        key = (app.app_id, repo.lower())
        try:
            answer = await jwt.request("GET", f"/repos/{repo}/installation")
        except GitHubError as error:
            if error.kind == "not_found":
                raise NotInstalled(repo, app.slug) from None
            raise
        number, permissions = _installation(answer)
        self.repos[key] = (number, permissions, now + INSTALLATION_TTL_S)
        self.granted[(app.app_id, number)] = (permissions, now + INSTALLATION_TTL_S)
        return number, permissions

    async def _granted(self, jwt: GitHubClient, app: App, number: int, now: float) -> dict[str, Any]:
        cached = self.granted.get((app.app_id, number))
        if cached is not None and cached[1] > now:
            return cached[0]
        answer = await jwt.request("GET", f"/app/installations/{number}")
        found, permissions = _installation(answer)
        if found != number:
            raise GitHubError("invalid_response", status=answer.status)
        self.granted[(app.app_id, number)] = (permissions, now + INSTALLATION_TTL_S)
        return permissions

    async def first(self, jwt: GitHubClient, app: App) -> int:
        """The installation of a use without a repository (module docstring)."""
        if app.installations:
            return app.installations[0][0]
        answer = await jwt.request("GET", "/app/installations", params={"per_page": 1})
        items = answer.data if isinstance(answer.data, list) else None
        if items is None:
            raise GitHubError("invalid_response", status=answer.status)
        if not items:
            raise GitHubError("not_found", status=answer.status)  # the App is installed nowhere
        number = items[0].get("id") if isinstance(items[0], dict) else None
        if not isinstance(number, int) or not _positive(number):
            raise GitHubError("invalid_response", status=answer.status)
        return number

    async def every(self, jwt: GitHubClient, app: App) -> list[int]:
        """Every installation of the App, once: the record's `installations` first, then `GET /app/installations`
        (paginated) with the JWT (module docstring, `github.list_repositories`)."""
        found = [number for number, _account in app.installations]
        for item in await jwt.items("/app/installations"):
            number = item.get("id") if isinstance(item, dict) else None
            if not isinstance(number, int) or not _positive(number):
                raise GitHubError("invalid_response")
            if number not in found:
                found.append(number)
        return found

    async def grant(
        self, jwt: GitHubClient, app: App, scope: Scope, now: float, *, installation: int | None = None
    ) -> Grant:
        """An installation token for the scope (module docstring); a scope without repository reads with the token of
        `installation` (default: the first one, `first`). The JWT client is only used when one must be minted or an
        installation looked up; uses of one token key wait for each other (`locks`), no other use does.

        A refusal of the mint for a repository (`refusal`: the installation is gone or no longer reaches the
        repository, or no longer grants the permissions read from it) drops the kept installation and permissions of
        the repository (`forget`) and tries once more with fresh ones. A refusal of the repository first asks GitHub
        for its installation (`located`): only GitHub's own `404` there is `NotInstalled`, a renamed repository and a
        failed read are passed on. Refused again, GitHub's refusal of the permissions is passed on, and a repository
        GitHub names an installation for but mints no token for is a contradiction of the moment (`contradicted`)."""
        again = False
        while True:  # at most twice: the second attempt returns or raises
            if scope.repo is None:
                number = installation if installation is not None else await self.first(jwt, app)
                permissions, repositories = dict(META), None  # `GET /installation/repositories` needs no more
                missing: tuple[str, ...] = ()
            else:
                number, granted = await self.installation(jwt, app, scope.repo, now)
                wants = wanted(scope.type, scope.extra, scope.reads)
                permissions = narrowed(wants, granted)
                missing = lacking(wants, permissions)
                repositories = [scope.repo.split("/", 1)[1]]
            name = None if repositories is None else repositories[0].lower()
            key = (app.app_id, number, name, tuple(sorted(permissions.items())))
            shared = quota.installation_key(app.app_id, number, name, permissions)
            async with self.locks.setdefault(key, asyncio.Lock()):
                cached = self.tokens.get(key)
                if cached is not None and cached[1] - TOKEN_MARGIN_S > now:
                    return Grant(number, cached[0], cached[1], permissions, shared, missing)
                try:
                    token, until = await mint(jwt, number, repositories=repositories, permissions=permissions)
                except GitHubError as error:
                    kind = refusal(error)
                    if scope.repo is None or kind is None:
                        raise
                    self.forget(app, number, scope.repo)
                    if kind == REFUSED_REPOSITORY:
                        await self.located(jwt, app, scope.repo, now)
                    if not again:
                        again = True
                        continue
                    if kind == REFUSED_PERMISSIONS:
                        raise
                    raise contradicted(error) from None
                self.tokens[key] = (token, until)
                return Grant(number, token, until, permissions, shared, missing)

    async def reader(self, jwt: GitHubClient, app: App, scope: Scope, now: float) -> Grant | None:
        """The read token of the scope's repository (module docstring, "Read token"): `grant` of `READER_TYPE` for
        that repository alone, so every operation type of one installation and repository reads with one permission
        set and one key. None for a scope without repository, and for a scope that reads a permission the read token
        does not ask for (`READ_ALL`, every permission of the scope but the write-only ones): its client then reads
        with its own token, as before."""
        if scope.repo is None or not set(wanted(scope.type, scope.extra, scope.reads)) - WRITE_ONLY <= READ_ALL:
            return None
        return await self.grant(jwt, app, Scope(READER_TYPE, scope.repo), now)

    def forget(self, app: App, number: int, repo: str) -> None:
        """Drop the kept installation of `repo` and the kept permissions of installation `number`."""
        self.repos.pop((app.app_id, repo.lower()), None)
        self.granted.pop((app.app_id, number), None)


REFUSED_REPOSITORY = "repository"
REFUSED_PERMISSIONS = "permissions"
NOT_ACCESSIBLE = "not accessible to the parent installation"
NOT_GRANTED = "permissions requested are not granted"


def refusal(error: GitHubError) -> str | None:
    """What GitHub refused when minting a token for a repository: `REFUSED_REPOSITORY` (`404`: the installation is
    gone; `422` "There is at least one repository that does not exist or is not accessible to the parent
    installation."), `REFUSED_PERMISSIONS` (`422` "The permissions requested are not granted to this installation."),
    None for any other failure."""
    message = error.message.lower()
    if error.kind == "not_found" or (error.kind == "unprocessable" and NOT_ACCESSIBLE in message):
        return REFUSED_REPOSITORY
    if error.kind == "unprocessable" and NOT_GRANTED in message:
        return REFUSED_PERMISSIONS
    return None


def contradicted(error: GitHubError) -> GitHubError:
    """The failure of a mint GitHub refused for the repository (`error`) although it names an installation that covers
    it: one of the two answers is outdated, so it is a failed read of the moment (retryable), never `NotInstalled`."""
    return GitHubError("invalid_response", status=error.status, retryable=True, message=error.message, call=error.call)


def _installation(answer: GitHubResponse) -> tuple[int, dict[str, Any]]:
    data = answer.data
    number = data.get("id") if isinstance(data, dict) else None
    permissions = data.get("permissions") if isinstance(data, dict) else None
    if not isinstance(number, int) or not _positive(number) or not isinstance(permissions, dict):
        raise GitHubError("invalid_response", status=answer.status)
    return number, dict(permissions)


ATTRIBUTE = "app_tokens"


def tokens_for(settings: Any) -> AppTokens:
    """The daemon's `AppTokens`, kept on its `GitHubSettings` (built on first use)."""
    found = getattr(settings, ATTRIBUTE, None)
    if isinstance(found, AppTokens):
        return found
    built = AppTokens()
    setattr(settings, ATTRIBUTE, built)
    return built


JWT_KEEP_S = 240
"""How long a signed App JWT is used again (`jwt_of`): it is then still valid for at least 300 s (`JWT_AHEAD_S`)."""


@functools.lru_cache(maxsize=32)
def _kept_jwt(issuer: str, private_key: str, period: int) -> str:
    """The App JWT signed for the start of a period of `JWT_KEEP_S`; a failure is not kept."""
    return app_jwt(issuer, private_key.encode("ascii"), period * JWT_KEEP_S)


def jwt_of(app: App, now: float) -> str:
    """The App JWT of a record; `AppKeyInvalid` when its key is not an RSA key in PEM.

    One JWT per key and period of `JWT_KEEP_S`: reading the key and signing take tens of milliseconds on the event
    loop, and every client of an App needs a JWT although its installation token is kept (`AppTokens`). On 2026-12-26
    the signatures took 6.8 % of the loop of a runner with 128 sessions."""
    try:
        return _kept_jwt(app.issuer, app.private_key, int(now // JWT_KEEP_S))
    except (ValueError, TypeError, UnicodeEncodeError):
        raise AppKeyInvalid from None
