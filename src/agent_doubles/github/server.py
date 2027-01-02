"""The HTTP server of the GitHub double and its control routes under ``/_double/``.

Routes (`ROUTES`, the REST subset the runner uses, 05-runner.md §11.4 and §12.1, 03-api.md §9):

- Device flow on the web host: ``POST /login/device/code``, ``POST /login/oauth/access_token`` (form or JSON
  parameters; JSON answers when ``Accept`` names ``application/json``, else form-encoded like GitHub) and
  ``GET /login/device`` (an informational page; the decision is made through ``POST /_double/device``).
- REST on the API host: user, installations and ``GET /user/repos``, repositories, commits, tarball (``302`` to the
  codeload-like route ``GET /codeload/{owner}/{repo}/legacy.tar.gz/{ref}``), contents (``GET …/contents/{path}?ref=``:
  a file base64-encoded or a directory's entries, HOT-54), refs, the Git Data API, compare, pull
  requests (``GET …/pulls`` filters by ``state``, ``head``, ``base`` and sorts by ``sort``/``direction``;
  ``PATCH …/pulls/{number}`` changes ``title``, ``body`` and ``state``, HOT-30), issues
  (``GET …/issues``: issues and pull requests in issue form, filtered by ``state`` and ``labels``, sorted by
  ``sort``/``direction``; ``GET``/``PATCH …/issues/{number}``, ``POST …/issues``, ``POST …/issues/{number}/labels``
  adds labels, ADR-1145) and issue comments. A repository
  with ``has_issues: false`` answers the issue routes ``410 Issues are disabled for this repo`` (comments too, unless
  the number is a pull request).
- Forks (HOT-33): ``GET``/``POST …/forks`` and ``POST …/merge-upstream`` as `agent_doubles.github.repos` describes
  them; a pull request's ``head`` may name a branch of another account's fork (``<owner>:<branch>``).
- Git fetch (HOT-58): ``POST /{owner}/{repo}.git/git-upload-pack`` on the web host, Git's smart HTTP protocol
  version 2 (``command=fetch`` with ``done``, also with a depth and a filter, and ``command=ls-refs``;
  `agent_doubles.github.gitpack` builds the pack from the object store), HTTP Basic with the token as password for a
  private repository. Git push (ADR-370 addendum of 2026-12-26): ``GET …/info/refs?service=git-receive-pack`` and
  ``POST …/git-receive-pack`` with a token that may write the repository's contents. Neither counts against the
  user's limit.
- Renamed repositories (HOT-56): every repository route answers a former name with ``301``/``307`` and ``Location``
  (`agent_doubles.github.repos`, ``former_names``).
- Git Data commits (KOR-47, ADR-078 "Pre-study"): ``POST …/git/commits`` takes ``author`` and ``committer``
  (``{name, email, date?}``; ``date`` in ISO 8601, stored in UTC with ``+0000``; the author defaults to the
  authenticated user with its ``email``, else its ``<id>+<login>@users.noreply.github.com`` address, at the double's
  logical time, the committer to the author) and ``signature`` (a string written into the ``gpgsig`` header, so the
  commit id is the one git computes for the signed object). Wrong JSON types are ``422`` in GitHub's wording. The
  ``verification`` of commit answers (git commit, REST commit, compare) and the account attribution by email
  (``author``/``committer`` of the REST commit) follow `agent_doubles.github.repos`.
- GraphQL (HOT-30): ``POST /graphql`` answers the two mutations of a pull request's draft state
  (``convertPullRequestToDraft``, ``markPullRequestReadyForReview``), with ``200`` and ``data`` or ``errors`` like
  GitHub; the node's repository is checked like a REST write of pull requests. It also answers the A38 guard's query of
  review threads and the background rounds' query of many pull requests (``query BackgroundPulls``, ADR-809). GraphQL
  requests count against their own ``graphql`` budget (``x-ratelimit-resource: graphql``), as at GitHub.
- SSH signing keys of the authenticated user: ``GET``/``POST /user/ssh_signing_keys``,
  ``GET``/``DELETE /user/ssh_signing_keys/{key_id}`` (``POST {title?, key}`` is ``201 {key, id, title,
  created_at}``; an invalid or already registered key ``422 Validation Failed``; another account's or an unknown key
  ``404``). A classic or OAuth App token needs ``read:ssh_signing_key`` (or a higher one) to read,
  ``write:ssh_signing_key`` (or ``admin:…``) to add, ``admin:ssh_signing_key`` to delete; without it the route is
  ``404`` with ``X-Accepted-OAuth-Scopes``, as GitHub answers missing scopes on user routes. GitHub App user tokens
  are ``403 Resource not accessible by integration`` (the App of ADR-015 requests no "SSH signing keys" account
  permission), fine-grained tokens ``403 Resource not accessible by personal access token`` (the double models no
  account permissions of fine-grained tokens).
- GitHub Actions (ADR-552): ``GET …/actions/runs`` (newest first, ``head_sha`` filter), ``GET …/actions/runs/{id}``,
  ``GET …/actions/runs/{id}/jobs`` and ``GET …/actions/jobs/{id}/logs``, which answers ``302`` to the plain text log
  under the double's own origin (``GET /actions-logs/{owner}/{repo}/{job_id}?token=``, a one-time token like the
  codeload route; a request there with ``Authorization`` is a failure) or ``410`` for a log GitHub no longer has; ``POST
  …/actions/runs/{id}/rerun`` and ``…/rerun-failed-jobs`` (``201 {}``; ``403`` for a run that has not finished, for a
  user who may only read the repository and, of ``rerun-failed-jobs``, for a run without a failed job). An App token
  needs the installation permission ``actions`` for the reads and ``actions: write`` for a re-run (``403`` otherwise).
  Tests add the runs to `Repo.workflow_runs`, as they add check runs. ``POST …/actions/workflows/{workflow}/dispatches``
  (ADR-1259, ``actions: write``) adds a queued run of the branch's tip, ``200`` with its ID with
  ``return_run_details``, else ``204``; ``422`` for a missing branch or a workflow without ``workflow_dispatch``.
  ``POST …/actions/runs/{id}/cancel`` (``actions: write``) ends an unfinished run ``cancelled`` (``202``; ``409`` for a
  finished run).
- GitHub Apps of organizations (ADR-681, seeded under ``apps``, `agent_doubles.github.repos`): with the App's JWT
  (`agent_doubles.github.appjwt`; a JWT that does not verify is ``401`` with GitHub's text, a JWT on any other route
  ``403 Resource not accessible by integration``) ``GET /app``, ``GET /app/installations``, ``GET
  /app/installations/{id}``, ``GET /repos/{owner}/{repo}/installation`` (``404`` when the App is not installed there)
  and ``POST /app/installations/{id}/access_tokens`` (``{repositories?, permissions?}`` narrow the token; ``201
  {token: "ghs_…", expires_at (one hour), permissions, repository_selection, repositories?}``; ``422`` for a
  repository or permission the installation lacks), and the App's webhook (ADR-2032 S1): ``GET /app/hook/deliveries``,
  ``GET /app/hook/deliveries/{id}``, ``POST /app/hook/deliveries/{id}/attempts`` and ``GET /app/hook/config``
  (`hookdeliveries.HookLedger`). An installation token acts as the bot user ``<slug>[bot]``: it reaches only its
  repositories (``404`` otherwise; a public repository's data it reads like anyone, as at GitHub), writes only with
  its permissions (``403 Resource not accessible by integration``), has no user routes (``GET /user`` and
  the others are ``403``), lists ``GET /installation/repositories``, and expires (``401 Bad credentials``).
  Pull requests, comments and reviews it creates are the bot's (``user.type`` ``Bot``).
  ``POST …/git/commits`` with it and without ``author``, ``committer`` and ``signature`` makes the bot author and
  committer (``<bot id>+<slug>[bot]@users.noreply.github.com``) and is
  verified ``valid`` (signed by GitHub; the double stores the commit object without GitHub's ``gpgsig`` and names its
  signature only in ``verification``); with a custom author or committer it stays ``unsigned``. A ref update (or a
  new ref) with it to a commit that changes ``.github/workflows/`` or holds a file there that differs from the default
  branch's (`_default_branch_gate`), and a merge of a pull request whose changes reach
  there, need ``workflows: write`` (``403`` otherwise), and so does ``POST …/git/trees`` with an entry below
  ``.github/workflows/`` (``403 Resource not accessible by integration`` otherwise, as GitHub answers it). On a
  repository it reaches, its reads need their permission as GitHub enforces it on a private repository
  (`READ_PERMISSIONS`: ``GET /pulls/{n}`` pull requests, ``GET /issues/{n}`` of a pull request's number pull requests),
  and the draft mutations of GraphQL also ``contents: write`` (`DRAFT_WRITES`).
  ``GET /users/{login}`` answers the public profile of any seeded account (a bot with ``type: Bot``; an unknown login
  ``404``), also without a credential, as GitHub does (`PUBLIC_ROUTES`: the only route that takes no credential; an
  unknown or revoked credential stays ``401``).
- ``POST /credentials/revoke`` (``{"credentials": [token, ...]}``, KOR-40): unauthenticated like GitHub's (a request
  with ``Authorization`` is ``403`` and a failure); known tokens are forgotten, answered ``202 {}``. The journal
  keeps only the length of each token (`CREDENTIAL_FIELDS`, HOT-11), like the ``Authorization`` header.

API requests must carry ``Accept: application/vnd.github+json``, ``X-GitHub-Api-Version: 2022-11-28`` and
``Authorization: Bearer <token>`` (``token <token>`` is accepted too, as by GitHub). A missing or different header is
answered as GitHub would and recorded as a failure (an unsupported version is ``400``, a missing credential ``401`` -
except on the public ``GET /users/{login}``); an unknown or revoked token is a plain ``401 Bad credentials`` (no
failure: revoked tokens are a legitimate test case). With a GitHub App token a repository the token's user cannot
reach through an installation is ``404``, a write without the installation permission ``403 Resource not accessible
by integration``. A personal access token (``classic``, ``fine_grained``) reaches its repositories without an
installation; installation routes answer it ``403``, a classic token without the scope ``repo`` (``public_repo`` for
a public repository) cannot write (``403 Resource not accessible by personal access token``), and ``GET /user`` names
its scopes in ``X-OAuth-Scopes``. ``personal_tokens`` of the seed (KOR-27) are classic tokens with the scope
``repo``. A repository of an organisation in the token's ``sso`` list is ``403`` with
``X-GitHub-SSO`` (SAML enforcement; the authorisation URL is on the double's own web origin). An OAuth
token (``gho_``, the device flow of the OAuth App or a seeded one) reaches every repository of its user; an
organisation's OAuth App restriction and classic-token policy answer ``403`` with GitHub's messages (KOR-65).
Unknown routes answer ``404``, are journaled and are
failures; so are invalid JSON bodies, forced ref updates outside a fork (the runner forces only the task's own fork
branch, `github.rebase` of FIX-02; there ``force: true`` moves the branch to any commit, as at GitHub) and a codeload
request that carries an ``Authorization`` header (a token forwarded across the redirect).

Every API answer carries the rate-limit headers (``x-ratelimit-limit``/``-remaining``/``-used``/``-reset``/
``-resource``) per user; faults (`agent_doubles.github.faults`) inject errors, rate limits, delays and disconnects.
A ``200`` answer of a ``GET`` carries a weak ``ETag`` (a digest of the body and of the credential, `etag`: as at
GitHub, another token gets another ``ETag``); a request whose ``If-None-Match`` names it is answered ``304`` without a
body and is not counted against the user's limit, as GitHub does (HOT-52).

Control routes (not journaled, not counted): ``GET /_double/state``, ``GET /_double/journal``,
``POST /_double/reset`` (empties the world, the plan, the device grants, the failures and the journal in memory),
``POST /_double/seed`` (`agent_doubles.github.repos`), ``GET|POST /_double/faults`` (``{"faults": [...]}``),
``POST /_double/expect`` (``{"expectations": [...]}``), ``GET|POST /_double/device`` (grants; user decision),
``POST /_double/clock`` (``{"advance": seconds}``), ``POST /_double/tokens`` (``{"revoke": "<token>"}``),
``POST /_double/organizations`` (an organisation's OAuth App and classic-token policies, KOR-65),
``POST /_double/commits`` (advance a branch by one commit, ``{"sha"}``; `agent_doubles.github.repos`, KOR-48),
``POST /_double/merges`` (a person merges an open pull request on GitHub, ``{"sha", "merged"}``; ADR-1433) and
``GET /_double/repos/{owner}/{repo}`` (refs, issues, pull requests and comments for assertions).

``GET …/pulls/{number}`` answers ``mergeable`` and ``mergeable_state`` as GitHub computes them, asynchronously: the
first read after the head or the base moved is ``null``/``"unknown"`` and starts the computation (KOR-48,
`agent_doubles.github.repos`); the word is ``draft``, ``dirty``, ``blocked``, ``behind``, ``unstable`` or ``clean`` from
the checks, the reviews and the rules of the base (`agent_doubles.github.render.mergeability`), and ``mergeable`` is
false for a conflict alone. The fault ``mergeable_unknown`` keeps reads unknown, the fault ``mergeable_stale``
answers the value of the base commit computed last while the base moved on (c92f3ca0), also in the background rounds'
GraphQL query. The list and
the create answer
carry no computed value (the list omits the fields).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, ClassVar, Self
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from agent_doubles.common.journal import Entry, Journal, decode_body, redact_fields, redact_headers
from agent_doubles.common.server import BodyError, DoubleHandler, DoubleServer
from agent_doubles.common.state import state_document
from agent_doubles.github import appjwt, gitpack, render
from agent_doubles.github.deviceflow import DeviceFlow, DeviceFlowError
from agent_doubles.github.faults import CONTINUING, Fault, FaultError, Plan, parse_expectation, parse_fault
from agent_doubles.github.hookdeliveries import HookLedger, Sink, http_sink
from agent_doubles.github.objects import (
    BLOB_MODES,
    FILE_MODE,
    TREE_MODE,
    Commit,
    ObjectError,
    ObjectStore,
    Signature,
    git_mode,
)
from agent_doubles.github.repos import (
    SHA_RE,
    STATE_REASONS,
    App,
    CheckRun,
    CommitStatus,
    Installation,
    Issue,
    Pull,
    Repo,
    Review,
    SeedError,
    Token,
    User,
    Verification,
    WorkflowJob,
    WorkflowRun,
    World,
    diff_trees,
    iso,
    noreply_email,
    parse_iso,
    tarball,
)

DOUBLE_NAME = "github"
# Body fields GitHub's API defines as credentials; the journal keeps only their length (HOT-11).
CREDENTIAL_FIELDS = frozenset({"credentials", "access_token", "refresh_token", "client_secret"})
ACCEPT = "application/vnd.github+json"
API_VERSION = "2022-11-28"
RATE_LIMIT = 5000
RATE_WINDOW = 3600
PER_PAGE = 30
MAX_PER_PAGE = 100
SECONDARY_MESSAGE = (
    "You have exceeded a secondary rate limit. Please wait a few minutes before you try again. If you reach out to "
    "GitHub Support for help, please include the request ID."
)
MISMATCH_PATH = ".double-tree-mismatch"
ISSUES_DISABLED = render.error_body(410, "Issues are disabled for this repo", docs="https://docs.github.com/v3/issues/")
APP_TOKEN_NEEDED = render.error_body(
    403,
    "You must authenticate with an access token authorized to a GitHub App in order to list installations",
    docs="https://docs.github.com/rest/apps/installations#list-app-installations-accessible-to-the-user-access-token",
)
SAML_MESSAGE = (
    "Resource protected by organization SAML enforcement. You must grant your Personal Access token access to this "
    "organization."
)
SAML_DOCS = "https://docs.github.com/articles/authenticating-to-a-github-organization-with-saml-single-sign-on/"
OAUTH_RESTRICTED_MESSAGE = (
    "Although you appear to have the correct authorization credentials, the `{org}` organization has enabled OAuth App"
    " access restrictions, meaning that data access to third-parties is limited. For more information on these"
    " restrictions, including how to enable this app, visit"
    " https://docs.github.com/articles/restricting-access-to-your-organization-s-data/"
)
OAUTH_DOCS = "https://docs.github.com/articles/restricting-access-to-your-organization-s-data/"
CLASSIC_FORBIDDEN_MESSAGE = (
    "`{org}` forbids access via a personal access token (classic). Please use a GitHub App, OAuth App, or a personal"
    " access token with fine-grained permissions."
)
ISSUE_SORTS = frozenset({"created", "updated", "comments"})
PULL_SORTS = frozenset({"created", "updated", "popularity", "long-running"})
REVIEW_EVENTS = {"APPROVE": "APPROVED", "REQUEST_CHANGES": "CHANGES_REQUESTED", "COMMENT": "COMMENTED"}
MERGE_METHODS = frozenset({"merge", "squash", "rebase"})
RULE_REFUSED = "Repository rule violations found\n\nMerge method {method} is not allowed by the rules of this branch.\n"
"""The `405` of a merge whose method a rule of the base branch does not allow (`Repo.branch_rules`)."""
DELETION_REFUSED = "Repository rule violations found\n\nCannot delete this branch\n\n"
"""The `422` of `DELETE …/git/refs/{ref}` for a branch with a rule of type `deletion` (`Repo.branch_rules`)."""
DELETION_DECLINED = "push declined due to repository rule violations"
"""Why a push that deletes such a branch is refused (``ng``)."""
SETTING_REFUSED = "Merge method {method} is not allowed on this repository"
"""The `405` of a merge whose method the repository's settings switch off (`Repo.merge_settings`)."""
SETTING_OF = {"merge": "allow_merge_commit", "squash": "allow_squash_merge", "rebase": "allow_rebase_merge"}


def merge_methods_of(rules: list[dict[str, Any]]) -> frozenset[str]:
    """The merge methods the rules of a branch leave: each rule of type `pull_request` with `allowed_merge_methods`
    narrows them, as GitHub enforces every active ruleset."""
    allowed = MERGE_METHODS
    for rule in rules:
        methods = rule.get("parameters", {}).get("allowed_merge_methods")
        if rule.get("type") == "pull_request" and isinstance(methods, list):
            allowed = allowed & frozenset(methods)
    return allowed


CHECK_STATUSES = frozenset({"queued", "in_progress", "completed"})
CHECK_CONCLUSIONS = frozenset({"success", "failure", "neutral", "cancelled", "skipped", "timed_out", "action_required"})
STATUS_STATES = frozenset({"error", "failure", "pending", "success"})
DEVICE_PAGE = (
    b"<!doctype html><title>Device activation</title><h1>Device activation (GitHub double)</h1>"
    b"<p>The test decides through POST /_double/device.</p>"
)
_PARAM_PATTERNS = {
    "owner": r"[^/]+",
    "repo": r"[^/]+",
    "installation_id": r"[0-9]+",
    "number": r"[0-9]+",
    "sha": r"[^/]+",
    "tree": r".+",
    "ref": r".+",
    "path": r".+",
    "basehead": r".+",
    "key_id": r"[0-9]+",
    "login": r"[^/]+",
    "run_id": r"[0-9]+",
    "job_id": r"[0-9]+",
    "workflow": r"[^/]+",
    "attempt_id": r"[0-9]+",
}


@dataclass(frozen=True)
class Route:
    """One route: method, path template, area (``login``, ``api``, ``codeload``, ``logs``) and handler name."""

    method: str
    template: str
    area: str
    name: str
    pattern: re.Pattern[str] = field(init=False, compare=False)

    def __post_init__(self) -> None:
        regex = re.sub(r"\{(\w+)\}", lambda m: f"(?P<{m.group(1)}>{_PARAM_PATTERNS[m.group(1)]})", self.template)
        object.__setattr__(self, "pattern", re.compile(f"^{regex}$"))

    @property
    def key(self) -> str:
        """``METHOD /template``: how faults and expectations name the route."""
        return f"{self.method} {self.template}"


ROUTES = (
    Route("POST", "/login/device/code", "login", "device_code"),
    Route("POST", "/login/oauth/access_token", "login", "access_token"),
    Route("GET", "/login/device", "login", "device_page"),
    Route("GET", "/user", "api", "user"),
    Route("GET", "/user/installations", "api", "installations"),
    Route("GET", "/user/installations/{installation_id}/repositories", "api", "installation_repositories"),
    Route("GET", "/user/repos", "api", "user_repos"),
    Route("GET", "/user/ssh_signing_keys", "api", "list_signing_keys"),
    Route("POST", "/user/ssh_signing_keys", "api", "create_signing_key"),
    Route("GET", "/user/ssh_signing_keys/{key_id}", "api", "get_signing_key"),
    Route("DELETE", "/user/ssh_signing_keys/{key_id}", "api", "delete_signing_key"),
    Route("GET", "/users/{login}", "api", "get_user"),
    Route("GET", "/app", "api", "app"),
    Route("GET", "/app/installations", "api", "app_installations"),
    Route("GET", "/app/installations/{installation_id}", "api", "app_installation"),
    Route("POST", "/app/installations/{installation_id}/access_tokens", "api", "app_access_token"),
    Route("GET", "/app/hook/deliveries", "api", "app_hook_deliveries"),
    Route("GET", "/app/hook/deliveries/{attempt_id}", "api", "app_hook_delivery"),
    Route("POST", "/app/hook/deliveries/{attempt_id}/attempts", "api", "app_hook_redeliver"),
    Route("GET", "/app/hook/config", "api", "app_hook_config"),
    Route("GET", "/installation/repositories", "api", "token_repositories"),
    Route("GET", "/repos/{owner}/{repo}/installation", "api", "repo_installation"),
    Route("GET", "/repos/{owner}/{repo}", "api", "repository"),
    Route("GET", "/repos/{owner}/{repo}/collaborators/{login}/permission", "api", "collaborator_permission"),
    Route("GET", "/repos/{owner}/{repo}/rules/branches/{ref}", "api", "branch_rules"),
    Route("GET", "/repos/{owner}/{repo}/forks", "api", "list_forks"),
    Route("POST", "/repos/{owner}/{repo}/forks", "api", "create_fork"),
    Route("POST", "/repos/{owner}/{repo}/merge-upstream", "api", "merge_upstream"),
    Route("GET", "/repos/{owner}/{repo}/commits/{ref}/check-runs", "api", "list_check_runs"),
    Route("GET", "/repos/{owner}/{repo}/commits/{ref}/status", "api", "combined_status"),
    Route("GET", "/repos/{owner}/{repo}/commits/{ref}/statuses", "api", "list_statuses"),
    Route("GET", "/repos/{owner}/{repo}/commits/{ref}", "api", "commit"),
    Route("GET", "/repos/{owner}/{repo}/tarball/{ref}", "api", "tarball"),
    Route("GET", "/repos/{owner}/{repo}/contents/{path}", "api", "contents"),
    Route("GET", "/repos/{owner}/{repo}/contents", "api", "contents"),
    Route("GET", "/codeload/{owner}/{repo}/legacy.tar.gz/{ref}", "codeload", "codeload"),
    Route("GET", "/repos/{owner}/{repo}/git/ref/{ref}", "api", "get_ref"),
    Route("POST", "/repos/{owner}/{repo}/git/refs", "api", "create_ref"),
    Route("PATCH", "/repos/{owner}/{repo}/git/refs/{ref}", "api", "update_ref"),
    Route("DELETE", "/repos/{owner}/{repo}/git/refs/{ref}", "api", "delete_ref"),
    Route("POST", "/repos/{owner}/{repo}/git/blobs", "api", "create_blob"),
    Route("GET", "/repos/{owner}/{repo}/git/blobs/{sha}", "api", "get_blob"),
    Route("POST", "/repos/{owner}/{repo}/git/trees", "api", "create_tree"),
    Route("GET", "/repos/{owner}/{repo}/git/trees/{tree}", "api", "get_tree"),
    Route("POST", "/repos/{owner}/{repo}/git/commits", "api", "create_commit"),
    Route("GET", "/repos/{owner}/{repo}/git/commits/{sha}", "api", "get_commit"),
    Route("GET", "/repos/{owner}/{repo}/compare/{basehead}", "api", "compare"),
    Route("GET", "/repos/{owner}/{repo}/pulls", "api", "list_pulls"),
    Route("POST", "/repos/{owner}/{repo}/pulls", "api", "create_pull"),
    Route("GET", "/repos/{owner}/{repo}/pulls/{number}", "api", "get_pull"),
    Route("PATCH", "/repos/{owner}/{repo}/pulls/{number}", "api", "update_pull"),
    Route("GET", "/repos/{owner}/{repo}/pulls/{number}/files", "api", "pull_files"),
    Route("GET", "/repos/{owner}/{repo}/pulls/{number}/commits", "api", "pull_commits"),
    Route("GET", "/repos/{owner}/{repo}/pulls/{number}/reviews", "api", "list_reviews"),
    Route("POST", "/repos/{owner}/{repo}/pulls/{number}/reviews", "api", "create_review"),
    Route("PUT", "/repos/{owner}/{repo}/pulls/{number}/merge", "api", "merge_pull"),
    Route("POST", "/repos/{owner}/{repo}/check-runs", "api", "create_check_run"),
    Route("POST", "/repos/{owner}/{repo}/statuses/{sha}", "api", "create_status"),
    Route("GET", "/repos/{owner}/{repo}/actions/runs", "api", "list_runs"),
    Route("GET", "/repos/{owner}/{repo}/actions/runs/{run_id}", "api", "get_run"),
    Route("GET", "/repos/{owner}/{repo}/actions/runs/{run_id}/jobs", "api", "list_jobs"),
    Route("POST", "/repos/{owner}/{repo}/actions/runs/{run_id}/rerun", "api", "rerun_run"),
    Route("POST", "/repos/{owner}/{repo}/actions/runs/{run_id}/rerun-failed-jobs", "api", "rerun_failed_jobs"),
    Route("POST", "/repos/{owner}/{repo}/actions/workflows/{workflow}/dispatches", "api", "dispatch_workflow"),
    Route("POST", "/repos/{owner}/{repo}/actions/runs/{run_id}/cancel", "api", "cancel_run"),
    Route("GET", "/repos/{owner}/{repo}/actions/jobs/{job_id}/logs", "api", "job_logs"),
    Route("GET", "/actions-logs/{owner}/{repo}/{job_id}", "logs", "job_log_text"),
    Route("GET", "/repos/{owner}/{repo}/issues", "api", "list_issues"),
    Route("POST", "/repos/{owner}/{repo}/issues", "api", "create_issue"),
    Route("GET", "/repos/{owner}/{repo}/issues/{number}", "api", "get_issue"),
    Route("PATCH", "/repos/{owner}/{repo}/issues/{number}", "api", "update_issue"),
    Route("POST", "/repos/{owner}/{repo}/issues/{number}/labels", "api", "add_labels"),
    Route("GET", "/repos/{owner}/{repo}/issues/{number}/comments", "api", "list_comments"),
    Route("GET", "/repos/{owner}/{repo}/issues/{number}/timeline", "api", "list_timeline"),
    Route("POST", "/repos/{owner}/{repo}/issues/{number}/comments", "api", "create_comment"),
    Route("POST", "/credentials/revoke", "revoke", "revoke_credentials"),
    Route("POST", "/graphql", "api", "graphql"),
    Route("POST", "/{owner}/{repo}.git/git-upload-pack", "git", "upload_pack"),
    Route("GET", "/{owner}/{repo}.git/info/refs", "git", "receive_pack_refs"),
    Route("POST", "/{owner}/{repo}.git/git-receive-pack", "git", "receive_pack"),
)
ROUTE_KEYS = frozenset(route.key for route in ROUTES)
GET_PULL = next(route for route in ROUTES if route.name == "get_pull")
UPDATE_REF = next(route for route in ROUTES if route.name == "update_ref")
LEASED_RE = re.compile(r"\bbeforeOid\s*:\s*\$before\b")
"""The lease of the mutation ``updateRefs`` in its query (`_update_refs`)."""
"""The route whose access rules the background rounds' GraphQL query follows (`_background_pulls`)."""
# What an API route handler returns: status, JSON payload (bytes for an empty redirect body) and extra headers.
Result = tuple[int, Any, list[tuple[str, str]]]
# Which installation permission a write route needs.
WRITE_PERMISSIONS = {
    "create_ref": "contents",
    "update_ref": "contents",
    "delete_ref": "contents",
    "create_blob": "contents",
    "create_tree": "contents",
    "create_commit": "contents",
    "merge_upstream": "contents",
    "create_pull": "pull_requests",
    "update_pull": "pull_requests",
    "graphql": "pull_requests",
    "create_comment": "issues",
    "create_issue": "issues",
    "update_issue": "issues",
    "rerun_run": "actions",
    "rerun_failed_jobs": "actions",
    "dispatch_workflow": "actions",
    "cancel_run": "actions",
}
ACTIONS_READS = frozenset({"list_runs", "get_run", "list_jobs", "job_logs"})
"""The reads of GitHub Actions (ADR-552): an App token needs the installation permission ``actions`` (read or write)."""
GOOD_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
"""Conclusions of a job that `…/rerun-failed-jobs` leaves as they are."""
PULL_WRITES = frozenset({"update_issue", "create_comment"})
"""Issue routes GitHub decides by `pull_requests: write` instead of `issues: write` for an App's installation token
when the number is a pull request (`_installation_write`)."""
INSTALLATION_WRITES = {**WRITE_PERMISSIONS, "merge_pull": "contents"}
"""Which permission a write route needs at ``write`` for an App's installation token (ADR-681): the routes of
`WRITE_PERMISSIONS`, and a merge of a pull request, which GitHub refuses without ``contents: write``."""
READ_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "repository": ("metadata",),
    "list_forks": ("metadata",),
    "branch_rules": ("metadata",),
    "commit": ("contents",),
    "tarball": ("contents",),
    "contents": ("contents",),
    "get_ref": ("contents",),
    "get_blob": ("contents",),
    "get_tree": ("contents",),
    "get_commit": ("contents",),
    "compare": ("contents",),
    "list_pulls": ("pull_requests",),
    "get_pull": ("pull_requests",),
    "pull_files": ("pull_requests",),
    "pull_commits": ("pull_requests",),
    "list_reviews": ("pull_requests",),
    "list_issues": ("issues",),
    "get_issue": ("issues",),
    "list_comments": ("issues", "pull_requests"),
    "list_timeline": ("issues", "pull_requests"),
    "list_check_runs": ("checks",),
    "combined_status": ("statuses",),
    **dict.fromkeys(ACTIONS_READS, ("actions",)),
}
"""Which installation permission a read route needs at ``read`` or more, as GitHub enforces it on a private repository
(ADR-681): one of them where GitHub takes either (the comments of an issue: issues or pull requests); ``metadata``
every installation token holds. ``GET /pulls/{n}`` needs pull requests: GitHub's list names contents as well, but it
refused that read to a token with contents alone on a private repository of a second organization. An issue route on
a pull request's number needs pull requests instead (`PULL_READS`, `_installation_read`)."""
PULL_READS = frozenset({"get_issue"})
"""Issue reads GitHub decides by `pull_requests` instead of `issues` for an App's installation token when the number is
a pull request (`_installation_read`; GitHub refused `GET /issues/{n}` of a pull request to a token with issues
alone)."""
DRAFT_WRITES = "contents"
"""What the draft mutations also need of an App's installation token besides pull requests at ``write``: GitHub answers
``markPullRequestReadyForReview`` and ``convertPullRequestToDraft`` ``FORBIDDEN`` without ``contents: write``."""
SIGNING_SCOPES = ("read:ssh_signing_key", "write:ssh_signing_key", "admin:ssh_signing_key")
"""The classic scopes of SSH signing keys, each including the ones before it."""
JWT_ROUTES = frozenset(
    {
        "app",
        "app_installations",
        "app_installation",
        "app_access_token",
        "repo_installation",
        "app_hook_deliveries",
        "app_hook_delivery",
        "app_hook_redeliver",
        "app_hook_config",
    }
)
"""The routes an App answers with its JWT (ADR-681); every other route refuses a JWT."""
USER_ROUTES = frozenset(
    {
        "user",
        "installations",
        "installation_repositories",
        "user_repos",
        "list_signing_keys",
        "create_signing_key",
        "get_signing_key",
        "delete_signing_key",
    }
)
"""The routes of the authenticated user: an installation token has none (``403``)."""
PUBLIC_ROUTES = frozenset({"get_user"})
"""Routes GitHub answers without a credential (a public profile; `agent-platform github connect --app-id` reads the
App's bot user so, ADR-681 section 6); with a credential they are checked like every route."""
NOT_BY_INTEGRATION = "Resource not accessible by integration"
WORKFLOWS_DIR = ".github/workflows/"
"""A tree entry below it needs `workflows: write` of an installation token (`_r_create_tree`)."""
WORKFLOW_REFUSED = "refusing to allow a GitHub App to create or update workflow `{path}` without `workflows` permission"
INSTALLATION_TOKEN_NEEDED = "You must authenticate with an installation access token in order to access this endpoint."
GITHUB_SIGNATURE = (
    "-----BEGIN PGP SIGNATURE-----\n\nwsBcBAABCAAQBQJdouble GitHub web-flow signature of the double\n"
    "-----END PGP SIGNATURE-----\n"
)
"""The ``verification.signature`` of a commit GitHub signs for an App (the double keeps no real key of GitHub)."""


GRAPHQL_MUTATIONS = ("convertPullRequestToDraft", "markPullRequestReadyForReview")
"""The GraphQL mutations the double answers (a pull request's draft state, HOT-30)."""
BACKGROUND_PULLS = "BackgroundPulls"
"""The operation name of the background rounds' query of many pull requests (ADR-809 section 3)."""
BACKGROUND_FIELDS = (
    "number state merged mergeable headRefName headRefOid headRepository { nameWithOwner databaseId }"
    " headRef { target { oid } } baseRefName baseRefOid baseRef { target { oid } }"
    " title body changedFiles author { __typename }"
)
"""The fields each pull request of that query reads (`agent_runner.github.pullbatch.FIELDS`)."""
BACKGROUND_ALIAS_RE = re.compile(r"(p[0-9]+): pullRequest\(number: \$(n[0-9]+)\)")
BACKGROUND_REFUSED = "Could not resolve to a Repository with the given name."
BRIEF_PULL = "BriefPull"
"""The operation name of the brief read of one pull request (`agent_runner.github.pullquery`)."""
BRIEF_FIELDS = "number title state isDraft url mergeable mergeStateStatus"
"""Fields the brief query must name (`agent_runner.github.pullquery.QUERY`); another form is a failure."""
CI_OPEN_PULLS = "CiOpenPulls"
"""The operation name of the CI controller's query of the open pull requests (`agent_runner.ci.github`)."""


def graphql_error(mutation: str | None, kind: str, message: str) -> dict[str, Any]:
    """A GraphQL answer with one error, as GitHub sends it with status ``200``."""
    error: dict[str, Any] = {"type": kind, "message": message, "locations": [{"line": 1, "column": 1}]}
    if mutation is None:
        return {"errors": [error]}
    return {"data": {mutation: None}, "errors": [{**error, "path": [mutation]}]}


def etag(payload: Any, credential: str = "") -> str:
    """The weak `ETag` of a JSON answer, as GitHub sends one with every `GET`: a digest of the body and of the
    credential that asked, because GitHub's `ETag` follows the `Authorization` header (`Vary: Accept, Authorization`):
    another token - also a renewed installation token of the same App - gets another `ETag` for the same body, so its
    conditional request with the first token's `ETag` is a counted `200` (ADR-809 section 1)."""
    data = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return f'W/"{hashlib.sha256(credential.encode() + b"\0" + data).hexdigest()[:40]}"'


def match_route(method: str, path: str) -> tuple[Route, dict[str, str]] | None:
    """The route for `method` and the (percent-decoded) `path`, with its parameters."""
    for route in ROUTES:
        if route.method == method:
            found = route.pattern.match(path)
            if found is not None:
                return route, found.groupdict()
    return None


class Reply(Exception):
    """An early answer from inside a route handler: status, body and extra headers."""

    def __init__(self, status: int, payload: Any, headers: tuple[tuple[str, str], ...] = ()) -> None:
        super().__init__(status)
        self.status = status
        self.payload = payload
        self.headers = headers


def not_found() -> Reply:
    return Reply(404, render.error_body(404, "Not Found"))


def unprocessable(message: str) -> Reply:
    return Reply(422, render.error_body(422, message))


def invalid(resource: str, name: str) -> Reply:
    """``422 Validation Failed`` for an invalid parameter."""
    return Reply(422, render.validation_error("", resource, name, code="invalid"))


def not_a(name: str, value: Any, kind: str) -> Reply:
    """``422`` for a body property of the wrong JSON type, as GitHub words it."""
    return unprocessable(f"Invalid request.\n\nFor 'properties/{name}', {json.dumps(value)} is not {kind}.")


@dataclass
class Call:
    """One API request being answered."""

    entry: Entry
    route: Route
    params: dict[str, str]
    query: dict[str, str]
    raw: bytes
    headers: dict[str, str]
    user: User | None = None
    token: Token | None = None
    repo: Repo | None = None
    fault: Fault | None = None
    app: App | None = None
    """The App of a request made with its JWT (ADR-681)."""
    anonymous: bool = False
    """A request of a public route without any credential (`PUBLIC_ROUTES`)."""

    @property
    def the_user(self) -> User:
        assert self.user is not None
        return self.user

    @property
    def the_token(self) -> Token:
        assert self.token is not None
        return self.token

    @property
    def the_repo(self) -> Repo:
        assert self.repo is not None
        return self.repo

    def json_body(self) -> dict[str, Any]:
        """The JSON object of the body (refusal ``400 Problems parsing JSON`` otherwise)."""
        try:
            body = json.loads(self.raw or b"null")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise Reply(400, render.error_body(400, "Problems parsing JSON"))
        return body


@dataclass
class _Downloads:
    """Download tokens of private-repository tarball redirects: token → (repository key, commit)."""

    tokens: dict[str, tuple[str, str]] = field(default_factory=dict)
    count: int = 0


class GitHubDouble:
    """A running GitHub double.

    `clock` gives seconds since the epoch (device-flow timing, rate-limit resets); ``POST /_double/clock`` advances
    it. `public_url` replaces the bound URL in answers (device ``verification_uri``, ``url`` fields, ``Link`` and
    ``Location`` headers) when clients reach the double through another address. `html_url` replaces the base of the
    web links in answers only (``html_url``, avatars, blob and raw links): an ``https`` site the clients never call,
    as GitHub answers with ``https`` links; the codeload redirect and the device verification page stay on the served
    base, so a client that follows them still reaches the double.
    """

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        journal_path: str | Path | None = None,
        clock: Callable[[], float] = time.time,
        public_url: str | None = None,
        html_url: str | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._offset = 0.0
        self._public_url = public_url.rstrip("/") if public_url else None
        self._html_url = html_url.rstrip("/") if html_url else None
        self.world = World()
        self.plan = Plan()
        self.device = DeviceFlow(self.clock, self._issue_token, lambda: self.served_url)
        self.journal = Journal(DOUBLE_NAME, journal_path)
        self._failures: list[str] = []
        self._requests = 0
        self._usage: dict[str, int] = {}
        self._reset_at: int | None = None
        self._downloads = _Downloads()
        self._token_count = 0
        self.hooks = HookLedger()
        self.hook_sink: Sink = http_sink
        """How the App webhooks of `hooks` post a delivery (a test passes one into the hub it runs in process)."""
        self._server = DoubleServer(_handler_for(self), host, port)

    # --- lifecycle ----------------------------------------------------------------------------------

    @property
    def url(self) -> str:
        """The bound base URL (put into ``GITHUB_API_URL`` and ``GITHUB_WEB_URL``)."""
        return self._server.url

    @property
    def served_url(self) -> str:
        """The base URL clients reach the double under (`public_url`, else the bound URL)."""
        return self._public_url or self.url

    @property
    def urls(self) -> render.Urls:
        base = self.served_url
        return render.Urls(base, self._html_url or base)

    def start(self) -> Self:
        self._server.start()
        return self

    def serve_forever(self) -> None:
        self._server.serve_forever()

    def stop(self) -> None:
        self._server.stop()

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # --- clock, failures, counters ------------------------------------------------------------------

    def clock(self) -> float:
        with self._lock:
            return self._clock() + self._offset

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._offset += seconds

    def fail(self, text: str) -> None:
        with self._lock:
            self._failures.append(text)

    def count_request(self) -> None:
        with self._lock:
            self._requests += 1

    @property
    def failures(self) -> list[str]:
        with self._lock:
            return list(self._failures)

    def rate_headers(
        self, user: User | None, exhausted_for: int | None = None, *, count: bool = True, resource: str = "core"
    ) -> list[tuple[str, str]]:
        """Rate-limit headers after counting one request of `user` (anonymous requests share one bucket) against
        `resource` - ``core``, or ``graphql`` for ``POST /graphql``, which GitHub counts apart (one point for each query
        of the double, ADR-809); `count` False leaves the request out, as GitHub does for a `304` of a conditional
        request (HOT-52)."""
        login = user.login.lower() if user else ""
        key = login if resource == "core" else f"{resource}:{login}"
        now = int(self.clock())
        with self._lock:
            if self._reset_at is None or now >= self._reset_at:
                self._reset_at = now + RATE_WINDOW
                self._usage.clear()
            used = self._usage[key] = self._usage.get(key, 0) + (1 if count else 0)
            reset = self._reset_at
        remaining = max(0, RATE_LIMIT - used)
        if exhausted_for is not None:
            remaining, reset = 0, now + exhausted_for
        return [
            ("x-ratelimit-limit", str(RATE_LIMIT)),
            ("x-ratelimit-remaining", str(remaining)),
            ("x-ratelimit-reset", str(reset)),
            ("x-ratelimit-used", str(min(used, RATE_LIMIT))),
            ("x-ratelimit-resource", resource),
        ]

    def _issue_token(self, login: str, kind: str = "app", scope: str = "") -> str:
        """A new token of the device flow: a GitHub App user token (``ghu_``) or, of the OAuth App, an OAuth token
        (``gho_``) with the requested scopes (KOR-65)."""
        with self.world.lock:
            self._token_count += 1
            digest = render.node_id("token", f"{login}:{self._token_count}")
            prefix = "gho_" if kind == "oauth" else "ghu_"
            token = prefix + re.sub(r"[^A-Za-z0-9]", "", digest + "0" * 36)[:36]
            self.world.add_token(login.lower(), token, kind, scope.split())
            if kind == "oauth":
                self.world.tokens[token].client = self.device.oauth_client_id
            return token

    def download_token(self, repo: Repo, sha: str) -> str:
        with self._lock:
            self._downloads.count += 1
            token = f"DL{self._downloads.count:010d}"
            self._downloads.tokens[token] = (repo.key, sha)
            return token

    def download_allowed(self, token: str, repo: Repo, sha: str) -> bool:
        with self._lock:
            return self._downloads.tokens.get(token) == (repo.key, sha)

    # --- control ------------------------------------------------------------------------------------

    def reset(self) -> None:
        """Empty the world, the plan, the device grants, the failures and the journal in memory."""
        self.world.clear()
        self.plan.clear()
        self.device.reset()
        with self._lock:
            self._failures.clear()
            self._requests = 0
            self._usage.clear()
            self._reset_at = None
            self._downloads.tokens.clear()
            self._downloads.count = 0
        with self.world.lock:
            self._token_count = 0
        self.hooks.reset()
        self.journal.clear()

    def seed(self, payload: Any) -> None:
        """Seed data, device-flow settings, faults and expectations; nothing is applied when any part is refused."""
        if not isinstance(payload, dict):
            raise SeedError("seed must be an object")
        faults = [parse_fault(raw, ROUTE_KEYS) for raw in _items(payload, "faults")]
        expectations = [parse_expectation(raw, ROUTE_KEYS) for raw in _items(payload, "expectations")]
        if "device_flow" in payload:
            DeviceFlow(self.clock, self._issue_token, lambda: "").configure(payload["device_flow"])
        with self.world.lock:
            self.world.seed(payload)
        if "device_flow" in payload:
            self.device.configure(payload["device_flow"])
        self.plan.add_faults(faults)
        self.plan.add_expectations(expectations)

    def state(self) -> dict[str, Any]:
        pending = self.plan.pending()
        with self._lock:
            failures, requests = list(self._failures), self._requests
        return state_document(DOUBLE_NAME, done=not pending, failures=failures, requests=requests, pending=pending)

    def inspect(self, owner: str, name: str) -> dict[str, Any] | None:
        """Refs, pull requests and comments of a repository (``GET /_double/repos/{owner}/{repo}``)."""
        with self.world.lock:
            repo = self.world.repo(owner, name)
            if repo is None:
                return None
            return {
                "full_name": repo.full_name,
                "refs": dict(sorted(repo.refs.items())),
                "issues": [
                    {
                        "number": i.number,
                        "title": i.title,
                        "body": i.body,
                        "state": i.state,
                        "state_reason": i.state_reason,
                        "labels": list(i.labels),
                        "assignees": list(i.assignees),
                        "user": i.user,
                    }
                    for i in repo.issues.values()
                ],
                "pulls": [
                    {
                        "number": p.number,
                        "title": p.title,
                        "body": p.body,
                        "head": p.head,
                        "base": p.base,
                        "draft": p.draft,
                        "state": p.state,
                        "labels": list(p.labels),
                        "user": p.user,
                    }
                    for p in repo.pulls.values()
                ],
                "comments": [{"id": c.id, "number": c.number, "body": c.body, "user": c.user} for c in repo.comments],
            }


def _items(payload: dict[str, Any], key: str) -> list[Any]:
    value = payload.get(key, [])
    if not isinstance(value, list):
        raise FaultError(f"{key} must be a list")
    return value


def _handler_for(double: GitHubDouble) -> type[BaseHTTPRequestHandler]:
    class Handler(_Handler):
        pass

    Handler.double = double
    return Handler


def request_id(entry: Entry) -> str:
    """The ``x-github-request-id`` of a journal entry."""
    return f"DBL0:{entry.seq:06d}"


def _page_args(query: dict[str, str]) -> tuple[int, int]:
    """``page`` (≥ 1) and ``per_page`` (1 to 100); invalid values fall back to the defaults, as GitHub does."""
    page = int(query["page"]) if query.get("page", "").isdigit() and int(query["page"]) > 0 else 1
    per_page = (
        int(query["per_page"]) if query.get("per_page", "").isdigit() and int(query["per_page"]) > 0 else PER_PAGE
    )
    return page, min(per_page, MAX_PER_PAGE)


def _signature(raw: Any, default: Signature, what: str) -> Signature:
    """`what` (``author`` or ``committer``) of ``POST …/git/commits``: a missing one is `default`; a value of the wrong
    JSON type is refused in GitHub's wording, a missing name or email or an unreadable date as before."""
    if raw is None:
        return default
    if not isinstance(raw, dict):
        raise not_a(what, raw, "an object")
    for key in ("name", "email", "date"):
        if raw.get(key) is not None and not isinstance(raw[key], str):
            raise not_a(key, raw[key], "a string")
    if raw.get("name") is None or raw.get("email") is None:
        raise unprocessable(f"Invalid request.\n\nInvalid {what}: name and email are required.")
    stamp = default.time
    if raw.get("date") is not None:
        try:
            stamp = parse_iso(raw["date"])
        except SeedError as exc:
            raise unprocessable(f"Invalid request.\n\nInvalid {what} date.") from exc
    return Signature(raw["name"], raw["email"], stamp)


def _tree_item_sha(objects: ObjectStore, item: dict[str, Any], path: str, kind: str) -> str | None:
    """The object id a tree entry names (a blob made from ``content``), None for a deletion (``sha: null``)."""
    if "content" in item:
        if kind != "blob" or not isinstance(item["content"], str) or item.get("sha") is not None:
            raise unprocessable(f"Invalid tree info: content of {path}")
        return objects.put_blob(item["content"].encode())
    if "sha" not in item:
        raise unprocessable(f"Invalid tree info: {path} needs sha or content")
    sha = item["sha"]
    if sha is not None and (not isinstance(sha, str) or objects.kind(sha) != kind):
        raise unprocessable(f"Invalid tree info: {kind} {sha} does not exist")
    return sha


def _tree_files(objects: ObjectStore, tree: str) -> dict[str, tuple[str, str]]:
    """The files below a tree by path, and its empty directories: git keeps their entries in a tree made from it."""
    entries = objects.walk(tree)
    return {path: (item.mode, item.sha) for path, item in entries if not item.is_tree or not objects.tree(item.sha)}


def _valid_path(path: Any) -> bool:
    return (
        isinstance(path, str)
        and bool(path)
        and "\0" not in path
        and all(part not in {"", ".", ".."} for part in path.split("/"))
    )


class _Handler(DoubleHandler):
    server_version = "github-double/1"
    double: ClassVar[GitHubDouble]

    def do_GET(self) -> None:
        self._route()

    def do_HEAD(self) -> None:
        self._route()

    def do_POST(self) -> None:
        self._route()

    def do_PATCH(self) -> None:
        self._route()

    def do_PUT(self) -> None:
        self._route()

    def do_DELETE(self) -> None:
        self._route()

    # --- plumbing -------------------------------------------------------------------------------------

    def _route(self) -> None:
        parts = urlsplit(self.path)
        try:
            raw = self.read_body()
            problem: BodyError | None = None
        except BodyError as exc:
            raw, problem = b"", exc
        if parts.path.startswith("/_double/"):
            self._control(parts.path, raw, problem)
            return
        body = redact_fields(decode_body(raw), CREDENTIAL_FIELDS)
        entry = self.double.journal.open(
            self.command, parts.path, parts.query, redact_headers(self.headers.items()), body
        )
        self.double.count_request()
        try:
            if problem is not None:
                entry.note = problem.message
                self.double.fail(f"{self.command} {parts.path}: {problem.message}")
                self._send(entry, problem.status, render.error_body(problem.status, problem.message))
            else:
                self._dispatch(entry, unquote(parts.path), dict(parse_qsl(parts.query)), raw)
        finally:
            self.double.journal.close(entry)

    def _send(
        self, entry: Entry, status: int, payload: Any, headers: Iterable[tuple[str, str]] = (), *, raw: bool = False
    ) -> None:
        entry.status = status
        sent = [("x-github-request-id", request_id(entry)), *headers]
        if raw:
            data, content_type = payload
            self.send_body(status, data, content_type, sent)
        else:
            self.send_json(status, payload, sent)

    def _dispatch(self, entry: Entry, path: str, query: dict[str, str], raw: bytes) -> None:
        double = self.double
        found = match_route(self.command, path)
        if found is None:
            text = f"unhandled route {self.command} {path}"
            entry.note = text
            double.fail(text)
            self._send(entry, 404, render.error_body(404, "Not Found"))
            return
        route, params = found
        entry.extra["route"] = route.key
        headers = {name.lower(): value for name, value in self.headers.items()}
        call = Call(entry, route, params, query, raw, headers)
        repo_key = f"{params['owner']}/{params['repo']}".lower() if "owner" in params else None
        for text in double.plan.observe(route.key, repo_key):
            double.fail(text)
        try:
            if route.area == "api":
                self._check_headers(call)
            call.fault = double.plan.take(route.key, repo_key)
            if call.fault is not None:
                entry.extra["fault"] = call.fault.kind
                if not self._apply_fault(call):
                    return
            if route.area == "api":
                self._api(call)
            else:
                getattr(self, f"_r_{route.name}")(call)
        except Reply as reply:
            self._answer(call, reply.status, reply.payload, reply.headers)

    def _apply_fault(self, call: Call) -> bool:
        """Answer an injected fault; True when the request continues to its (possibly altered) normal answer."""
        fault = call.fault
        assert fault is not None
        call.entry.note = f"fault {fault.kind}"
        if fault.kind == "slow":
            time.sleep(fault.delay_ms / 1000)
        if fault.kind in CONTINUING:
            return True
        if fault.kind == "disconnect":
            self.close_connection = True
            return False
        headers: list[tuple[str, str]] = []
        if fault.retry_after is not None:
            headers.append(("retry-after", str(fault.retry_after)))
        if fault.kind == "error":
            payload = render.error_body(fault.status, "Server Error")
        elif fault.kind == "retry_after":
            payload = render.error_body(429, "Too Many Requests")
        elif fault.kind == "secondary_rate_limit":
            payload = render.error_body(403, SECONDARY_MESSAGE)
        else:
            payload = render.error_body(fault.status, "API rate limit exceeded for user.")
        self._answer(call, fault.status, payload, headers)
        return False

    def _answer(self, call: Call, status: int, payload: Any, headers: Iterable[tuple[str, str]] = ()) -> None:
        """A JSON answer; API answers carry the version and rate-limit headers."""
        sent = list(headers)
        if isinstance(payload, bytes):
            self._send(
                call.entry, status, (payload, "text/html; charset=utf-8"), [*sent, *self._api_headers(call)], raw=True
            )
            return
        if call.route.method == "GET" and status == 200 and call.route.area == "api":
            tag = etag(payload, call.token.token if call.token is not None else "")
            if call.headers.get("if-none-match") == tag:
                # GitHub answers an unchanged resource of a conditional request with 304 and does not count it
                self._send(
                    call.entry, 304, (b"", "application/json"), [*sent, *self._api_headers(call, False)], raw=True
                )
                return
            sent.append(("etag", tag))
        sent += self._api_headers(call)
        self._send(call.entry, status, payload, sent)

    def _api_headers(self, call: Call, count: bool = True) -> list[tuple[str, str]]:
        sent: list[tuple[str, str]] = []
        if call.route.area == "api":
            limited = call.fault is not None and call.fault.kind in {"exhaust", "primary_rate_limit"}
            exhausted = call.fault.reset_in if call.fault is not None and limited else None
            sent += [
                ("x-github-api-version-selected", API_VERSION),
                ("x-github-media-type", "github.v3; format=json"),
                *self.double.rate_headers(
                    call.user, exhausted, count=count, resource="graphql" if call.route.name == "graphql" else "core"
                ),
            ]
        return sent

    # --- API checks -----------------------------------------------------------------------------------

    def _check_headers(self, call: Call) -> None:
        """The header rules of 05 §12.1 (violations are failures) and the token's user, if the token is known."""
        double = self.double
        route = call.route
        version = call.headers.get("x-github-api-version")
        if version is None:
            double.fail(f"{route.key}: missing X-GitHub-Api-Version")
        elif version != API_VERSION:
            double.fail(f"{route.key}: unsupported X-GitHub-Api-Version {version!r}")
            raise Reply(400, render.error_body(400, f"API version '{version}' is not supported."))
        if call.headers.get("accept") != ACCEPT:
            double.fail(f"{route.key}: Accept is not {ACCEPT}")
        scheme, _, token = call.headers.get("authorization", "").partition(" ")
        if (scheme.lower() not in {"bearer", "token"} or not token) and route.name in PUBLIC_ROUTES:
            call.anonymous = True  # GitHub answers public data without a credential
            return
        if scheme.lower() not in {"bearer", "token"} or not token:
            double.fail(f"{route.key}: request without credentials")
            raise Reply(401, render.error_body(401, "Requires authentication"))
        token = token.strip()
        world = double.world
        with world.lock:
            if appjwt.looks_like(token):  # an App's JWT (ADR-681)
                found = appjwt.verify(token, world.app_for_issuer, double.clock())
                if isinstance(found, str):
                    raise Reply(401, render.error_body(401, found))
                call.app = found
                return
            call.user = world.user_for_token(token)
            call.token = world.tokens.get(token) if call.user is not None else None
            expires = call.token.expires if call.token is not None else None
            if expires is not None and expires <= double.clock():  # an installation token lives one hour
                call.user, call.token = None, None

    def _api(self, call: Call) -> None:
        route = call.route
        world = self.double.world
        with world.lock:
            if call.app is not None:
                if route.name not in JWT_ROUTES:
                    raise Reply(403, render.error_body(403, NOT_BY_INTEGRATION))
            elif call.anonymous:
                pass  # a public route without a credential (`PUBLIC_ROUTES`)
            elif call.user is None:
                raise Reply(401, render.error_body(401, "Bad credentials"))
            elif route.name in JWT_ROUTES:
                raise Reply(401, render.error_body(401, appjwt.UNDECODABLE))
            elif call.the_token.kind == "installation" and route.name in USER_ROUTES:
                raise Reply(403, render.error_body(403, NOT_BY_INTEGRATION))
            elif "owner" in call.params:
                self._check_repo_access(call)
            status, payload, headers = getattr(self, f"_r_{route.name}")(call)
        self._answer(call, status, payload, headers)

    def _check_repo_access(self, call: Call) -> None:
        """SAML enforcement, then the repository (``404``), then the write right of the token (``403``)."""
        world = self.double.world
        token = call.the_token
        owner = call.params["owner"]
        if owner.lower() in token.sso:
            sso = f"required; url={self.double.served_url}/orgs/{owner}/sso?authorization_request=x"
            raise Reply(403, render.error_body(403, SAML_MESSAGE, docs=SAML_DOCS), (("x-github-sso", sso),))
        call.repo = repo = world.repo(owner, call.params["repo"])
        if repo is None:
            self._check_moved(call)
        needed = WRITE_PERMISSIONS.get(call.route.name)
        if token.kind == "installation":  # an App's installation token (ADR-681): its repositories, its permissions
            needed = INSTALLATION_WRITES.get(call.route.name)
            if repo is None or not (token.reaches(repo) or (needed is None and not repo.private)):
                raise not_found()
            if not token.reaches(repo):  # a public repository's data: every installation token reads it
                return
            needed = self._installation_write(call, repo, needed)
            if needed is not None and not token.grants(needed):
                raise Reply(403, render.error_body(403, NOT_BY_INTEGRATION))
            readable = self._installation_read(call, repo, READ_PERMISSIONS.get(call.route.name, ()))
            if needed is None and readable and not any(token.reads(name) for name in readable):
                raise Reply(403, render.error_body(403, NOT_BY_INTEGRATION))
            return
        self._check_policies(token, owner, repo, needed is not None)
        read_only = repo is not None and needed == "contents" and repo.key in call.the_user.readonly
        if token.kind != "app":
            if repo is None or not token.reaches(repo) or read_only:
                raise not_found()
            if needed is not None and not token.can_write(repo):
                raise Reply(403, render.error_body(403, "Resource not accessible by personal access token"))
            return
        inst = world.installation_for(call.the_user, repo) if repo else None
        if inst is None:
            raise not_found()
        if (
            read_only
            or (needed is not None and inst.permissions.get(needed) != "write")
            or (call.route.name in ACTIONS_READS and "actions" not in inst.permissions)
        ):
            raise Reply(403, render.error_body(403, "Resource not accessible by integration"))

    @staticmethod
    def _installation_write(call: Call, repo: Repo, needed: str | None) -> str | None:
        """The write permission an installation token needs for the route: on an issue number that is a pull request,
        GitHub decides `PATCH /issues/{n}` and `POST /issues/{n}/comments` by `pull_requests: write` and refuses
        `issues: write` alone (`403`); on an issue, by `issues: write`."""
        on_pull = _Handler._on_pull(call, repo)
        return "pull_requests" if call.route.name in PULL_WRITES and on_pull else needed

    @staticmethod
    def _installation_read(call: Call, repo: Repo, readable: tuple[str, ...]) -> tuple[str, ...]:
        """The read permissions an installation token needs for the route: on an issue number that is a pull request,
        GitHub decides `GET /issues/{n}` by `pull_requests` and refuses `issues` alone (`PULL_READS`)."""
        return ("pull_requests",) if call.route.name in PULL_READS and _Handler._on_pull(call, repo) else readable

    @staticmethod
    def _on_pull(call: Call, repo: Repo) -> bool:
        """Whether the route's `number` is a pull request of `repo`."""
        number = call.params.get("number")
        return isinstance(number, str) and number.isdigit() and int(number) in repo.pulls

    def _check_moved(self, call: Call) -> None:
        """The redirect of a former name of a repository the token reaches (HOT-56, `repos` module docstring)."""
        world = self.double.world
        moved = world.moved_to(call.params["owner"], call.params["repo"])
        if moved is None:
            return
        token = call.the_token
        reached = token.reaches(moved) if token.kind != "app" else world.installation_for(call.the_user, moved)
        if not reached:
            return
        url = f"{self.double.urls.api}/repositories/{moved.id}"
        status = 301 if call.route.method == "GET" else 307
        raise Reply(status, render.error_body(status, "Moved Permanently", url=url), (("location", url),))

    def _check_policies(self, token: Token, owner: str, repo: Repo | None, write: bool) -> None:
        """An organisation's restriction of OAuth Apps and of classic tokens (KOR-65), as GitHub answers it."""
        org = self.double.world.organization(owner)
        if org is None or repo is None:
            return
        if token.kind == "oauth" and org.refuses_oauth(token.client) and (repo.private or write):
            raise Reply(403, render.error_body(403, OAUTH_RESTRICTED_MESSAGE.format(org=org.login), docs=OAUTH_DOCS))
        if token.kind == "classic" and org.classic_forbidden:
            raise Reply(403, render.error_body(403, CLASSIC_FORBIDDEN_MESSAGE.format(org=org.login)))

    def _can_push(self, call: Call, repo: Repo) -> bool:
        """Whether the token may push to `repo` (``permissions.push`` of repository answers)."""
        token = call.the_token
        if repo.key in call.the_user.readonly:
            return False
        if token.kind != "app":
            return token.can_write(repo)
        inst = self.double.world.installation_for(call.the_user, repo)
        return inst is not None and inst.permissions.get("contents") == "write"

    def _paginate(self, call: Call, items: list[Any]) -> tuple[list[Any], list[tuple[str, str]]]:
        """The page of `items` the query asks for, with the ``Link`` header GitHub sends."""
        page, per_page = _page_args(call.query)
        last = max(1, -(-len(items) // per_page))
        links = []
        base = f"{self.double.urls.api}{call.entry.path}"

        def link(number: int, rel: str) -> str:
            query = {**call.query, "per_page": str(per_page), "page": str(number)}
            return f'<{base}?{urlencode(query)}>; rel="{rel}"'

        if page > 1:
            links += [link(min(page - 1, last), "prev"), link(1, "first")]
        if page < last:
            links += [link(page + 1, "next"), link(last, "last")]
        headers = [("link", ", ".join(links))] if links else []
        return items[(page - 1) * per_page : page * per_page], headers

    # --- credential revocation ----------------------------------------------------------------------

    def _r_revoke_credentials(self, call: Call) -> None:
        if call.headers.get("authorization"):
            self.double.fail(f"{call.route.key}: request with credentials")
            raise Reply(403, render.error_body(403, "Must not be authenticated"))
        credentials = call.json_body().get("credentials")
        if not isinstance(credentials, list) or not credentials or not all(isinstance(t, str) for t in credentials):
            raise unprocessable("Invalid request.")
        with self.double.world.lock:
            known = sum(self.double.world.revoke_token(token) for token in credentials)
        call.entry.extra["revoked"] = known
        self._answer(call, 202, {})

    # --- device flow --------------------------------------------------------------------------------

    def _login_params(self, call: Call) -> dict[str, str]:
        params = dict(call.query)
        if "json" in call.headers.get("content-type", ""):
            body = call.json_body()
            params.update({key: str(value) for key, value in body.items()})
        else:
            params.update(dict(parse_qsl(call.raw.decode("utf-8", "replace"))))
        return params

    def _login_answer(self, call: Call, status: int, payload: dict[str, Any]) -> None:
        if "json" in call.headers.get("accept", ""):
            self._send(call.entry, status, payload)
        else:
            data = urlencode({key: str(value) for key, value in payload.items()}).encode()
            self._send(call.entry, status, (data, "application/x-www-form-urlencoded; charset=utf-8"), raw=True)

    def _r_device_code(self, call: Call) -> None:
        status, payload = self.double.device.request_code(self._login_params(call))
        self._login_answer(call, status, payload)

    def _r_access_token(self, call: Call) -> None:
        self._login_answer(call, 200, self.double.device.poll(self._login_params(call)))

    def _r_device_page(self, call: Call) -> None:
        self._send(call.entry, 200, (DEVICE_PAGE, "text/html; charset=utf-8"), raw=True)

    # --- users and installations --------------------------------------------------------------------

    def _r_user(self, call: Call) -> Result:
        user = call.the_user
        token = call.the_token
        headers = []
        if token.kind in {"classic", "oauth"}:
            headers = [("x-oauth-scopes", ", ".join(token.scopes)), ("x-accepted-oauth-scopes", "")]
        return 200, render.authenticated_user(self.double.urls, user, self.double.world.base_time), headers

    @staticmethod
    def _need_app_token(call: Call) -> None:
        if call.the_token.kind != "app":
            raise Reply(403, APP_TOKEN_NEEDED)

    def _r_installations(self, call: Call) -> Result:
        self._need_app_token(call)
        world = self.double.world
        found = world.visible_installations(call.the_user)
        page, headers = self._paginate(call, found)
        listed = [render.installation(self.double.urls, world, inst) for inst in page]
        return 200, {"total_count": len(found), "installations": listed}, headers

    def _r_installation_repositories(self, call: Call) -> Result:
        self._need_app_token(call)
        world = self.double.world
        inst = world.installations.get(int(call.params["installation_id"]))
        if inst is None or inst not in world.visible_installations(call.the_user):
            raise not_found()
        repos = world.installation_repos(inst)
        page, headers = self._paginate(call, repos)
        push = inst.permissions.get("contents") == "write"
        listed = [render.repository(self.double.urls, repo, form="installation", push=push) for repo in page]
        payload = {"total_count": len(repos), "repository_selection": inst.selection, "repositories": listed}
        return 200, payload, headers

    def _r_user_repos(self, call: Call) -> Result:
        """``GET /user/repos`` by full name (``affiliation``, ``visibility``, ``sort`` and ``direction`` are
        accepted and ignored)."""
        repos = self.double.world.token_repos(call.the_user, call.the_token)
        page, headers = self._paginate(call, repos)
        return 200, [render.repository(self.double.urls, r, push=self._can_push(call, r)) for r in page], headers

    def _r_get_user(self, call: Call) -> Result:
        """``GET /users/{login}``: the public profile of a seeded account (an App's bot user ``<slug>[bot]`` has the
        type ``Bot``), also without a credential (`PUBLIC_ROUTES`); an unknown login is ``404``."""
        user = self.double.world.users.get(call.params["login"].lower())
        if user is None:
            raise not_found()
        return 200, render.public_user(self.double.urls, user, self.double.world.base_time), []

    def _r_collaborator_permission(self, call: Call) -> Result:
        """``GET /repos/{r}/collaborators/{login}/permission`` (ADR-983, the label `ci` after Review 1): the base
        permission of a seeded account on the repository - ``admin`` for its owner, ``read`` for one of its ``readonly``
        list, ``write`` for a repository of its ``collaborator`` list or of an installation it is a user of with
        ``contents: write``, else ``none``; an unknown login is ``404``, as GitHub answers for an account that does not
        exist."""
        world = self.double.world
        user = world.users.get(call.params["login"].lower())
        if user is None:
            raise not_found()
        repo = call.the_repo
        inst = world.installation_for(user, repo)
        if repo.owner.lower() == user.login.lower():
            permission = "admin"
        elif repo.key in user.readonly:
            permission = "read"
        elif repo.key in user.collaborator or (inst is not None and inst.permissions.get("contents") == "write"):
            permission = "write"
        else:
            permission = "none"
        return 200, {"permission": permission, "role_name": permission, "user": {"login": user.login}}, []

    # --- GitHub Apps of organizations (ADR-681) ----------------------------------------------------

    def _r_app(self, call: Call) -> Result:
        """``GET /app`` with the App's JWT."""
        assert call.app is not None
        return 200, render.github_app(self.double.urls, call.app), []

    def _r_app_installations(self, call: Call) -> Result:
        """``GET /app/installations`` with the App's JWT (a plain array, paginated)."""
        assert call.app is not None
        world = self.double.world
        page, headers = self._paginate(call, world.app_installations(call.app))
        return 200, [render.installation(self.double.urls, world, inst) for inst in page], headers

    def _app_installation(self, call: Call) -> Installation:
        assert call.app is not None
        found = self.double.world.installations.get(int(call.params["installation_id"]))
        if found is None or found.app_id != call.app.id:
            raise not_found()
        return found

    def _r_app_installation(self, call: Call) -> Result:
        """``GET /app/installations/{id}`` with the App's JWT; another App's installation is ``404``."""
        return 200, render.installation(self.double.urls, self.double.world, self._app_installation(call)), []

    def _r_app_access_token(self, call: Call) -> Result:
        """``POST /app/installations/{id}/access_tokens`` with the App's JWT and an optional body ``{repositories,
        permissions}`` (`World.mint`): ``201`` with the token, ``422`` for a repository or permission the installation
        does not have."""
        assert call.app is not None
        inst = self._app_installation(call)
        body = call.json_body() if call.raw else {}
        names, permissions = body.get("repositories"), body.get("permissions")
        if names is not None and (not isinstance(names, list) or not all(isinstance(n, str) for n in names)):
            raise not_a("repositories", names, "of type array")
        if permissions is not None and (
            not isinstance(permissions, dict) or not all(isinstance(v, str) for v in permissions.values())
        ):
            raise not_a("permissions", permissions, "of type object")
        try:
            token, repos = self.double.world.mint(call.app, inst, names, permissions, int(self.double.clock()))
        except SeedError as refused:
            raise unprocessable(str(refused)) from None
        call.entry.extra["minted"] = {"repositories": names, "permissions": token.permissions}
        return 201, render.access_token(self.double.urls, token, repos), []

    def _r_app_hook_deliveries(self, call: Call) -> Result:
        """``GET /app/hook/deliveries`` with the App's JWT (ADR-2032 S1, `hookdeliveries.HookLedger.page`): ``404``
        for an App without a webhook; ``per_page`` (at most 100) and ``cursor`` page newest first, the next page in
        ``Link``."""
        assert call.app is not None
        if self.double.hooks.hook(call.app.id) is None:
            raise not_found()
        _page, per_page = _page_args(call.query)
        items, following = self.double.hooks.page(
            call.app.id, call.query.get("cursor"), per_page, int(self.double.clock())
        )
        headers = []
        if following is not None:
            query = urlencode({"per_page": str(per_page), "cursor": following})
            headers.append(("link", f'<{self.double.urls.api}{call.entry.path}?{query}>; rel="next"'))
        return 200, items, headers

    def _r_app_hook_delivery(self, call: Call) -> Result:
        """``GET /app/hook/deliveries/{id}`` with the App's JWT (ADR-2032, amendment of 2026-12-31,
        `hookdeliveries.HookLedger.content`): one attempt with its headers and payload, ``404`` for one the App's
        webhook does not list."""
        assert call.app is not None
        found = self.double.hooks.content(call.app.id, int(call.params["attempt_id"]), int(self.double.clock()))
        if found is None:
            raise not_found()
        return 200, found, []

    def _r_app_hook_redeliver(self, call: Call) -> Result:
        """``POST /app/hook/deliveries/{id}/attempts`` with the App's JWT (ADR-2032 S1c,
        `hookdeliveries.HookLedger.redeliver`): ``202`` with an empty object once the delivery was sent again, ``404``
        for an attempt the App's webhook does not list, ``422`` while the hook is not active, and the status a test set
        with `HookLedger.refuse`."""
        assert call.app is not None
        status = self.double.hooks.redeliver(
            call.app.id, int(call.params["attempt_id"]), sink=self.double.hook_sink, now=int(self.double.clock())
        )
        if status == 202:
            return 202, {}, []
        return status, {"message": "Redelivery is not possible for this delivery"}, []

    def _r_app_hook_config(self, call: Call) -> Result:
        """``GET /app/hook/config`` with the App's JWT (ADR-2032 S1c): the URL the App's webhook posts to, ``404`` for
        an App without a webhook."""
        assert call.app is not None
        hook = self.double.hooks.hook(call.app.id)
        if hook is None:
            raise not_found()
        return 200, {"url": hook.url, "content_type": "json", "insecure_ssl": "0"}, []

    def _r_repo_installation(self, call: Call) -> Result:
        """``GET /repos/{owner}/{repo}/installation`` with the App's JWT: the App's installation that covers the
        repository, ``404`` when there is none (or the repository does not exist); ``301`` for the former name of a
        repository an installation of the App covers."""
        assert call.app is not None
        world = self.double.world
        names = call.params["owner"], call.params["repo"]
        repo, moved = world.repo(*names), world.moved_to(*names)
        if moved is not None and world.app_installation_for(call.app, moved) is not None:
            url = f"{self.double.urls.api}/repositories/{moved.id}/installation"
            raise Reply(301, render.error_body(301, "Moved Permanently", url=url), (("location", url),))
        inst = world.app_installation_for(call.app, repo) if repo is not None else None
        if inst is None:
            raise not_found()
        return 200, render.installation(self.double.urls, world, inst), []

    def _r_token_repositories(self, call: Call) -> Result:
        """``GET /installation/repositories`` with an installation token: the repositories the token reaches."""
        token = call.the_token
        if token.kind != "installation":
            raise Reply(403, render.error_body(403, INSTALLATION_TOKEN_NEEDED))
        world = self.double.world
        repos = sorted((repo for repo in world.repos.values() if token.reaches(repo)), key=lambda repo: repo.key)
        page, headers = self._paginate(call, repos)
        push = token.grants("contents")
        listed = [render.repository(self.double.urls, repo, form="installation", push=push) for repo in page]
        inst = world.installations[int(token.installation or 0)]
        return 200, {"total_count": len(repos), "repository_selection": inst.selection, "repositories": listed}, headers

    # --- SSH signing keys ---------------------------------------------------------------------------

    @staticmethod
    def _signing_scope(call: Call, needed: str) -> None:
        """The token's right to the SSH signing keys of its user (module docstring); `needed` is the lowest scope."""
        token = call.the_token
        if token.kind == "app":
            raise Reply(403, render.error_body(403, "Resource not accessible by integration"))
        if token.kind == "fine_grained":
            raise Reply(403, render.error_body(403, "Resource not accessible by personal access token"))
        accepted = SIGNING_SCOPES[SIGNING_SCOPES.index(needed) :]
        if not set(accepted) & set(token.scopes):
            raise Reply(404, render.error_body(404, "Not Found"), (("x-accepted-oauth-scopes", ", ".join(accepted)),))

    def _r_list_signing_keys(self, call: Call) -> Result:
        self._signing_scope(call, "read:ssh_signing_key")
        keys = self.double.world.user_signing_keys(call.the_token.login)
        page, headers = self._paginate(call, keys)
        return 200, [render.ssh_signing_key(key) for key in page], headers

    def _r_create_signing_key(self, call: Call) -> Result:
        self._signing_scope(call, "write:ssh_signing_key")
        body = call.json_body()
        key, title = body.get("key"), body.get("title", "")
        if key is None:
            raise unprocessable('Invalid request.\n\n"key" wasn\'t supplied.')
        if not isinstance(key, str):
            raise not_a("key", key, "a string")
        if title is not None and not isinstance(title, str):
            raise not_a("title", title, "a string")
        try:
            created = self.double.world.add_signing_key(call.the_token.login, title or "", key)
        except SeedError as exc:
            raise Reply(422, render.validation_error(str(exc), "SshSigningKey", "key")) from exc
        return (
            201,
            render.ssh_signing_key(created),
            [("location", f"{self.double.urls.api}/user/ssh_signing_keys/{created.id}")],
        )

    def _signing_key(self, call: Call) -> int:
        """The id of a signing key of the token's user (``404`` for any other)."""
        found = self.double.world.signing_keys.get(int(call.params["key_id"]))
        if found is None or found.login != call.the_token.login:
            raise not_found()
        return found.id

    def _r_get_signing_key(self, call: Call) -> Result:
        self._signing_scope(call, "read:ssh_signing_key")
        key = self.double.world.signing_keys[self._signing_key(call)]
        return 200, render.ssh_signing_key(key), []

    def _r_delete_signing_key(self, call: Call) -> Result:
        self._signing_scope(call, "admin:ssh_signing_key")
        del self.double.world.signing_keys[self._signing_key(call)]
        return 204, b"", []

    # --- repositories, commits, tarball -------------------------------------------------------------

    def _r_repository(self, call: Call) -> Result:
        return 200, self._repository(call, call.the_repo), []

    def _repository(self, call: Call, repo: Repo) -> dict[str, Any]:
        """A repository answer with the token's permissions (a ``readonly`` repository: the role triage)."""
        push = self._can_push(call, repo)
        triage = push or repo.key in call.the_user.readonly
        return render.repository(self.double.urls, repo, push=push, triage=triage)

    # --- forks (HOT-33) -------------------------------------------------------------------------------

    def _r_list_forks(self, call: Call) -> Result:
        world, token = self.double.world, call.the_token
        reached = {found.key for found in world.token_repos(call.the_user, token)}
        found = [repo for repo in world.forks(call.the_repo) if repo.key in reached]
        page, headers = self._paginate(call, found)
        return 200, [self._repository(call, repo) for repo in page], headers

    def _r_create_fork(self, call: Call) -> Result:
        repo, world = call.the_repo, self.double.world
        if not repo.allow_forking and world.fork_of(repo, call.the_user.login) is None:
            raise Reply(403, render.error_body(403, "Forking is disabled for this repository."))
        made = world.add_fork(repo, call.the_user)
        return 202, self._repository(call, made), []

    def _r_merge_upstream(self, call: Call) -> Result:
        repo = call.the_repo
        branch = call.json_body().get("branch")
        parent = repo.parent
        ours = repo.branch(branch) if isinstance(branch, str) else None
        theirs = parent.branch(branch) if parent is not None and isinstance(branch, str) else None
        if parent is None or ours is None or theirs is None:
            raise unprocessable("Branch could not be synced: it is missing in the fork or in its upstream.")
        upstream = f"{parent.owner}:{branch}"
        if theirs in repo.ancestors(ours):
            payload = {"message": "This branch is not behind the upstream", "merge_type": "none"}
            return 200, {**payload, "base_branch": upstream}, []
        if ours not in repo.ancestors(theirs):
            raise Reply(409, render.error_body(409, "There are merge conflicts"))
        repo.refs[f"refs/heads/{branch}"] = theirs
        repo.pushed = int(self.double.clock())
        payload = {"message": f"Successfully fetched and fast-forwarded from upstream {upstream}."}
        return 200, {**payload, "merge_type": "fast-forward", "base_branch": upstream}, []

    def _resolve(self, call: Call, ref: str) -> str:
        sha = call.the_repo.resolve(ref)
        if sha is None:
            raise unprocessable(f"No commit found for SHA: {ref}")
        return sha

    def _r_commit(self, call: Call) -> Result:
        sha = self._resolve(call, call.params["ref"])
        return 200, render.commit(self.double.urls, self.double.world, call.the_repo, sha), []

    def _r_tarball(self, call: Call) -> Result:
        repo = call.the_repo
        sha = repo.resolve(call.params["ref"])
        if sha is None:
            raise not_found()
        location = f"{self.double.served_url}/codeload/{repo.full_name}/legacy.tar.gz/{sha}"
        if repo.private:
            location += f"?token={self.double.download_token(repo, sha)}"
        return 302, b"", [("location", location)]

    def _r_contents(self, call: Call) -> Result:
        """``GET …/contents/{path}?ref=``: a file (base64) or the entries of a directory, without a path of the
        root, at the ref (default branch without one); ``404`` for a path or ref the repository does not have
        (HOT-54)."""
        repo = call.the_repo
        sha = repo.resolve(call.query.get("ref") or repo.default_branch)
        if sha is None:
            raise not_found()
        path = call.params.get("path", "").strip("/")
        tree = repo.tree_of(sha)
        files = repo.objects.files(tree)
        if path in files:
            data = repo.objects.blob(files[path].sha)
            name = path.rpartition("/")[2]
            payload = {"type": "file", "name": name, "path": path, "sha": files[path].sha, "size": len(data)}
            return 200, {**payload, "encoding": "base64", "content": base64.b64encode(data).decode()}, []
        entries: dict[str, str] = {}
        start = f"{path}/" if path else ""  # no path: the root
        for found in files:
            if found.startswith(start):
                first, _, rest = found[len(start) :].partition("/")
                entries[first] = "dir" if rest else "file"
        if not entries:
            raise not_found()
        ids = {found: entry.sha for found, entry in repo.objects.walk(tree)}
        listing = [
            {"type": kind, "name": name, "path": f"{start}{name}", "sha": ids[f"{start}{name}"]}
            for name, kind in sorted(entries.items())
        ]
        return 200, listing, []

    def _r_codeload(self, call: Call) -> None:
        double = self.double
        if "authorization" in call.headers:
            double.fail("codeload request carries an Authorization header (credential forwarded on redirect)")
        with double.world.lock:
            repo = double.world.repo(call.params["owner"], call.params["repo"])
            sha = repo.resolve(call.params["ref"]) if repo else None
            if repo is None or sha is None:
                raise not_found()
            if repo.private and not double.download_allowed(call.query.get("token", ""), repo, sha):
                raise not_found()
            data = tarball(repo, sha)
        disposition = f"attachment; filename={repo.owner}-{repo.name}-{sha[:7]}.tar.gz"
        self._send(call.entry, 200, (data, "application/x-gzip"), [("content-disposition", disposition)], raw=True)

    def _r_upload_pack(self, call: Call) -> None:
        """Git's smart HTTP fetch, protocol version 2 (HOT-58, `gitpack`): HTTP Basic with the token as password; a
        private repository needs a token that reaches it (``401`` without a usable credential, ``404`` when
        the token does not reach it). Every commit reachable from a ref or a pull request head of the
        repository is served, and every blob of it by its SHA (as to a partial clone); another ``want`` is an
        ``ERR not our ref`` line, and a request whose ``object-format`` (``sha1`` when it names none) is not
        the repository's is an ``ERR mismatched object format`` line, as git answers."""
        double = self.double
        if call.headers.get("git-protocol") != "version=2":
            double.fail("git-upload-pack without Git-Protocol: version=2")
        with double.world.lock:
            repo = double.world.repo(call.params["owner"], call.params["repo"])
            if repo is None:
                raise not_found()
            if repo.private:
                self._git_access(call, repo)
            prefixes = gitpack.ref_prefixes(call.raw)
            if prefixes is not None:
                pulls = {f"refs/pull/{pull.number}/head": repo.head_of(pull) for pull in repo.pulls.values()}
                refs = {**repo.refs, **{name: sha for name, sha in pulls.items() if sha is not None}}
                data = gitpack.listed(refs, f"refs/heads/{repo.default_branch}", prefixes)
                if gitpack.requested_format(call.raw) != repo.objects.object_format:
                    data = gitpack.error("mismatched object format")
                self._send(call.entry, 200, (data, "application/x-git-upload-pack-result"), [], raw=True)
                return
            try:
                wants, kept = gitpack.parse_fetch(call.raw), gitpack.limits(call.raw)
            except gitpack.FetchError as error:
                double.fail(f"git-upload-pack: {error}")
                raise Reply(400, render.error_body(400, str(error))) from None
            served: set[str] = set()
            heads = [*repo.refs.values(), *(repo.head_of(pull) for pull in repo.pulls.values())]
            for head in heads:
                if head is not None and head not in served:
                    served |= repo.ancestors(head)
            named = {"blob", "tree"}
            missing = [want for want in wants if want not in served and repo.objects.kind(want) not in named]
            if gitpack.requested_format(call.raw) != repo.objects.object_format:
                data = gitpack.error("upload-pack: mismatched object format")
            elif missing:
                data = gitpack.error(f"upload-pack: not our ref {missing[0]}")
            else:
                cut = None if kept.depth is None else gitpack.shallow(repo.objects, wants, kept.depth)[1]
                data = gitpack.answer(gitpack.pack(repo.objects, wants, kept), cut)
        self._send(call.entry, 200, (data, "application/x-git-upload-pack-result"), [], raw=True)

    def _r_receive_pack_refs(self, call: Call) -> None:
        """What a push is offered: every ref of the repository with its object, and the capabilities."""
        with self.double.world.lock:
            repo = self._git_writes(call)
            if call.query.get("service") != "git-receive-pack":
                self.double.fail("info/refs for another service than git-receive-pack")
            data = gitpack.offer(repo.refs, repo.objects.object_format)
        self._send(call.entry, 200, (data, "application/x-git-receive-pack-advertisement"), [], raw=True)

    def _r_receive_pack(self, call: Call) -> None:
        """A push (`gitpack`): the pack's objects are stored, then each command is judged on its own as GitHub judges a
        ref: ``old`` must be the ref's object, a branch moves forward only (but in a fork, as `_r_update_ref`), and the
        rules of an App's workflow changes apply (`_workflow_gate`, `_default_branch_gate`)."""
        double = self.double
        with double.world.lock:
            repo = self._git_writes(call)
            try:
                commands, data = gitpack.parse_push(call.raw)
                if data:
                    gitpack.unpack(repo.objects, data)
            except (gitpack.FetchError, ObjectError) as error:
                double.fail(f"git-receive-pack: {error}")
                raise Reply(400, render.error_body(400, str(error))) from None
            results = [(command.ref, self._pushed(call, repo, command)) for command in commands]
            call.entry.extra["refs"] = [f"{command.old[:7]}..{command.new[:7]} {command.ref}" for command in commands]
            raw = gitpack.report(results)
        self._send(call.entry, 200, (raw, "application/x-git-receive-pack-result"), [], raw=True)

    def _pushed(self, call: Call, repo: Repo, command: gitpack.Command) -> str | None:
        """Carry one command out; None, or why it is refused (``ng``)."""
        if repo.refs.get(command.ref) != (None if command.creates else command.old):
            return "failed to update ref"
        if command.deletes:
            return self._deleted(repo, command.ref)
        if repo.objects.kind(command.new) != "commit":
            return "missing necessary objects"
        moved = command.ref.startswith("refs/heads/") and not command.creates
        if moved and repo.parent is None and command.old not in repo.ancestors(command.new):
            return "non-fast-forward"
        try:
            self._workflow_gate(call, repo.branch(repo.default_branch) if command.creates else command.old, command.new)
            self._default_branch_gate(call, command.new)
        except Reply:
            return "refusing to allow a GitHub App to create or update workflow without `workflows` permission"
        repo.refs[command.ref] = command.new
        repo.pushed = int(self.double.clock())
        return None

    def _deleted(self, repo: Repo, ref: str) -> str | None:
        """Carry the deletion of a ref out; None, or why a rule of the repository refuses it."""
        if self._deletion_ruled(repo, ref):
            return DELETION_DECLINED
        self._drop_ref(repo, ref)
        return None

    def _git_writes(self, call: Call) -> Repo:
        """The repository of a push; its token must reach it and write its contents."""
        world = self.double.world
        repo = world.repo(call.params["owner"], call.params["repo"])
        if repo is None:
            raise Reply(404, render.error_body(404, "Repository not found."))
        call.token = self._git_access(call, repo)
        call.user = world.user_for_token(call.token.token)
        allowed = call.token.grants("contents") if call.token.kind == "installation" else self._can_push(call, repo)
        if not allowed:
            raise Reply(403, render.error_body(403, "Write access to repository not granted."))
        call.repo = repo
        return repo

    def _git_access(self, call: Call, repo: Repo) -> Token:
        """The token of a Git request (HTTP Basic, the password), which must reach `repo`."""
        world = self.double.world
        scheme, _, value = call.headers.get("authorization", "").partition(" ")
        token: str | None = None
        if scheme.lower() == "basic":
            try:
                token = base64.b64decode(value, validate=True).decode().partition(":")[2]
            except (binascii.Error, UnicodeDecodeError):
                token = None
        user = None if not token else world.user_for_token(token)
        found = None if user is None or token is None else world.tokens.get(token)
        if user is None or found is None:
            challenge = (("www-authenticate", 'Basic realm="GitHub"'),)
            raise Reply(401, render.error_body(401, "Authentication failed"), challenge)
        reached = found.reaches(repo) if found.kind != "app" else world.installation_for(user, repo) is not None
        if not reached or (found.kind == "installation" and not found.reads("contents")):
            raise Reply(404, render.error_body(404, "Repository not found."))
        return found

    # --- refs -----------------------------------------------------------------------------------------

    def _r_get_ref(self, call: Call) -> Result:
        name = f"refs/{call.params['ref']}"
        sha = call.the_repo.refs.get(name)
        if sha is None:
            raise not_found()
        return 200, render.ref(self.double.urls, call.the_repo, name, sha), []

    def _commit_sha(self, call: Call, value: Any) -> str:
        if not isinstance(value, str) or call.the_repo.objects.kind(value) != "commit":
            raise unprocessable("Object does not exist")
        return value

    def _r_create_ref(self, call: Call) -> Result:
        body = call.json_body()
        repo = call.the_repo
        name = body.get("ref")
        if not isinstance(name, str) or not re.match(r"^refs/(heads|tags)/[^\s~^:?*\[\\]+$", name) or ".." in name:
            raise unprocessable("Reference name is not well formed")
        sha = self._commit_sha(call, body.get("sha"))
        if name in repo.refs:
            raise unprocessable("Reference already exists")
        self._workflow_gate(call, repo.branch(repo.default_branch), sha)
        self._default_branch_gate(call, sha)
        repo.refs[name] = sha
        repo.pushed = int(self.double.clock())
        payload = render.ref(self.double.urls, repo, name, sha)
        return 201, payload, [("location", payload["url"])]

    def _r_update_ref(self, call: Call) -> Result:
        body = call.json_body()
        repo = call.the_repo
        name = f"refs/{call.params['ref']}"
        forced = body.get("force", False)
        if forced is not False and (forced is not True or repo.parent is None):
            self.double.fail(f"{call.route.key}: forced ref update of {name}")
            raise unprocessable("Forced updates are refused by the double")
        if name not in repo.refs:
            raise unprocessable("Reference does not exist")
        sha = self._commit_sha(call, body.get("sha"))
        if not forced and repo.refs[name] not in repo.ancestors(sha):
            raise unprocessable("Update is not a fast forward")
        self._workflow_gate(call, repo.refs[name], sha)
        self._default_branch_gate(call, sha)
        repo.refs[name] = sha
        repo.pushed = int(self.double.clock())
        return 200, render.ref(self.double.urls, repo, name, sha), []

    def _r_delete_ref(self, call: Call) -> Result:
        """``DELETE …/git/refs/{ref}``: ``204`` without a body; ``422`` for a ref that does not exist and for a branch
        a rule of type ``deletion`` protects (`DELETION_REFUSED`). The request names no commit, so GitHub compares no
        head here; the runner deletes a branch only with a push, whose old value GitHub compares (`_pushed`)."""
        repo = call.the_repo
        name = f"refs/{call.params['ref']}"
        if name not in repo.refs:
            raise unprocessable("Reference does not exist")
        if self._deletion_ruled(repo, name):
            raise unprocessable(DELETION_REFUSED)
        self._drop_ref(repo, name)
        return 204, b"", []

    @staticmethod
    def _deletion_ruled(repo: Repo, name: str) -> bool:
        """A rule of type ``deletion`` is active for the branch `name` names (`Repo.branch_rules`)."""
        rules = repo.branch_rules.get(name.removeprefix("refs/heads/"), []) if name.startswith("refs/heads/") else []
        return any(rule.get("type") == "deletion" for rule in rules)

    def _drop_ref(self, repo: Repo, name: str) -> None:
        """Delete the ref `name`; GitHub closes the open pull requests of the repository whose head is a deleted
        branch of the repository itself."""
        del repo.refs[name]
        if not name.startswith("refs/heads/"):
            return
        now = self.double.world.stamp()
        for pull in repo.pulls.values():
            if pull.state == "open" and pull.source is None and pull.head == name.removeprefix("refs/heads/"):
                pull.state, pull.closed, pull.updated = "closed", now, now

    def _workflow_gate(self, call: Call, old: str | None, new: str) -> None:
        """An installation token without ``workflows: write`` may not move a ref to a commit that changes a file below
        ``.github/workflows/`` against `old` (the default branch's tip for a new ref), nor merge a pull request whose
        changes since its merge base do (`old` the base tip, `new` the head): ``403`` as GitHub refuses an App's
        workflow change (ADR-681)."""
        token = call.the_token
        if token.kind != "installation" or token.grants("workflows"):
            return
        repo = call.the_repo
        base = repo.merge_base(old, new) if old is not None else None
        objects = repo.objects
        old_tree = objects.commit(base).tree if base is not None else objects.put_tree([])
        changes = diff_trees(objects, old_tree, objects.commit(new).tree)
        names = [name for change in changes for name in (change.path, change.previous) if name is not None]
        path = next((name for name in names if name.startswith(".github/workflows/")), None)
        if path is not None:
            raise Reply(403, render.error_body(403, WORKFLOW_REFUSED.format(path=path)))

    def _default_branch_gate(self, call: Call, new: str) -> None:
        """An installation token without ``workflows: write`` may not set a ref to a commit that holds a file below
        ``.github/workflows/`` the default branch does not hold with the same content, also when the move itself changes
        none (a branch behind a workflow change of the default branch): ``403 Resource not accessible by integration``,
        as GitHub answered the push of such a branch on 2026-12-24 (ADR-681)."""
        token = call.the_token
        if token.kind != "installation" or token.grants("workflows"):
            return
        repo = call.the_repo
        objects = repo.objects
        tip = repo.branch(repo.default_branch)
        theirs = {} if tip is None else objects.files(objects.commit(tip).tree)
        for path, entry in objects.files(objects.commit(new).tree).items():
            if path.startswith(WORKFLOWS_DIR) and (path not in theirs or theirs[path].sha != entry.sha):
                raise Reply(403, render.error_body(403, NOT_BY_INTEGRATION))

    # --- git data -------------------------------------------------------------------------------------

    def _r_create_blob(self, call: Call) -> Result:
        body = call.json_body()
        content, encoding = body.get("content"), body.get("encoding", "utf-8")
        if not isinstance(content, str):
            raise unprocessable('Invalid request.\n\n"content" wasn\'t supplied.')
        if encoding == "base64":
            try:
                data = base64.b64decode(content, validate=False)
            except binascii.Error as exc:
                raise unprocessable("Invalid Base64") from exc
        elif encoding in {"utf-8", "utf8"}:
            data = content.encode()
        else:
            raise unprocessable(f"encoding must be utf-8 or base64, not {encoding!r}")
        sha = call.the_repo.objects.put_blob(data)
        payload = render.blob_created(self.double.urls, call.the_repo, sha)
        return 201, payload, [("location", payload["url"])]

    def _r_get_blob(self, call: Call) -> Result:
        sha = call.params["sha"]
        if call.the_repo.objects.kind(sha) != "blob":
            raise not_found()
        return 200, render.blob(self.double.urls, call.the_repo, sha), []

    def _r_create_tree(self, call: Call) -> Result:
        body = call.json_body()
        objects = call.the_repo.objects
        entries = body.get("tree")
        if not isinstance(entries, list):
            raise unprocessable('Invalid request.\n\n"tree" wasn\'t supplied.')
        files: dict[str, tuple[str, str]] = {}
        base = body.get("base_tree")
        if base is not None:
            if not isinstance(base, str) or objects.kind(base) != "tree":
                raise unprocessable("Invalid tree info: base_tree is not a tree")
            files = _tree_files(objects, base)
        token = call.the_token
        workflow = any(isinstance(item, dict) and str(item.get("path")).startswith(WORKFLOWS_DIR) for item in entries)
        if workflow and token.kind == "installation" and not token.grants("workflows"):
            # GitHub refuses an App's tree with an entry below `.github/workflows/` without `workflows: write`
            raise Reply(403, render.error_body(403, NOT_BY_INTEGRATION))
        for item in entries:
            self._apply_tree_item(objects, files, item)
        if call.fault is not None and call.fault.kind == "tree_mismatch":
            files[MISMATCH_PATH] = (FILE_MODE, objects.put_blob(b"mismatch\n"))
        try:
            sha = objects.build(files)
        except ObjectError as exc:
            raise unprocessable(f"Invalid tree info: {exc}") from exc
        payload = render.tree(self.double.urls, call.the_repo, sha, recursive=False)
        return 201, payload, [("location", payload["url"])]

    @staticmethod
    def _apply_tree_item(objects: ObjectStore, files: dict[str, tuple[str, str]], item: Any) -> None:
        """Apply one entry of ``POST …/git/trees`` to the flattened `files` (a tree entry replaces the directory)."""
        if not isinstance(item, dict) or not _valid_path(item.get("path")):
            raise unprocessable("Invalid tree info: every entry needs a relative path without empty, . or .. parts")
        path = item["path"]
        mode, kind = git_mode(str(item.get("mode", ""))), item.get("type")
        if mode not in BLOB_MODES | {TREE_MODE} or kind != ("tree" if mode == TREE_MODE else "blob"):
            raise unprocessable(f"Invalid tree info: mode {item.get('mode')!r} and type {kind!r} of {path}")
        below = [p for p in files if p == path or p.startswith(f"{path}/")]
        sha = _tree_item_sha(objects, item, path, kind)
        if sha is None and not below:
            raise unprocessable(f"Invalid tree info: cannot delete missing path {path}")
        filled = [p for p, (kept, _) in files.items() if kept == TREE_MODE and path.startswith(f"{p}/")]
        for p in below if sha is None else [*below, *filled]:
            del files[p]
        if sha is None:
            return
        if mode == TREE_MODE and objects.tree(sha):
            files.update({f"{path}/{sub}": entry for sub, entry in _tree_files(objects, sha).items()})
        else:
            files[path] = (mode, sha)

    def _r_get_tree(self, call: Call) -> Result:
        repo = call.the_repo
        value = call.params["tree"]
        kind = repo.objects.kind(value)
        commit: str | None = None
        if kind == "tree":
            sha = value
        else:
            commit = value if kind == "commit" else repo.resolve(value) if not SHA_RE.match(value) else None
            if commit is None:
                raise not_found()
            sha = repo.tree_of(commit)
        payload = render.tree(self.double.urls, repo, sha, recursive="recursive" in call.query)
        if commit is not None:  # GitHub names the commit it was asked with, not the tree it lists (seen 2026-12-24)
            payload["sha"], payload["url"] = commit, payload["url"].replace(sha, commit)
        if call.fault is not None and call.fault.kind == "truncated":
            payload["tree"] = payload["tree"][: call.fault.limit]
            payload["truncated"] = True
        return 200, payload, []

    def _r_create_commit(self, call: Call) -> Result:
        body = call.json_body()
        repo = call.the_repo
        objects = repo.objects
        message, tree, parents = body.get("message"), body.get("tree"), body.get("parents", [])
        if not isinstance(message, str):
            raise unprocessable('Invalid request.\n\n"message" wasn\'t supplied.')
        if not isinstance(tree, str) or objects.kind(tree) != "tree":
            raise unprocessable("Tree SHA does not exist")
        if not isinstance(parents, list) or any(not isinstance(p, str) or objects.kind(p) != "commit" for p in parents):
            raise unprocessable("Parent SHA does not exist or is not a commit object")
        signature = body.get("signature")
        if signature is not None and not isinstance(signature, str):
            raise not_a("signature", signature, "a string")
        user = call.the_user
        world = self.double.world
        email = user.email or noreply_email(user)
        default = Signature(user.name or user.login, email, world.stamp())
        author = _signature(body.get("author"), default, "author")
        committer = _signature(body.get("committer"), author, "committer")
        commit = Commit(tree, tuple(parents), author, committer, message, signature)
        sha = objects.put_commit(commit)
        plain = all(body.get(name) is None for name in ("author", "committer", "signature"))
        if call.the_token.kind == "installation" and plain and sha not in repo.verifications:
            # GitHub signs a commit an App creates without custom author, committer and signature (ADR-681): the bot
            # is author and committer, the verification is GitHub's
            signed = commit.unsigned_payload().decode()
            repo.verifications[sha] = Verification(True, "valid", GITHUB_SIGNATURE, signed, world.stamp())
        elif signature is not None and sha not in repo.verifications:
            repo.verifications[sha] = world.verify(commit)
        payload = render.git_commit(self.double.urls, repo, sha)
        return 201, payload, [("location", payload["url"])]

    def _r_get_commit(self, call: Call) -> Result:
        sha = call.params["sha"]
        if call.the_repo.objects.kind(sha) != "commit":
            raise not_found()
        return 200, render.git_commit(self.double.urls, call.the_repo, sha), []

    def _r_compare(self, call: Call) -> Result:
        basehead = call.params["basehead"]
        base_ref, sep, head_ref = basehead.partition("...")
        if not sep:
            base_ref, sep, head_ref = basehead.partition("..")
        repo = call.the_repo
        base, head = repo.resolve(base_ref), repo.resolve(head_ref)
        if not sep or base is None or head is None:
            raise not_found()
        if repo.merge_base(base, head) is None:
            raise Reply(404, render.error_body(404, f"No common ancestor between {base_ref} and {head_ref}."))
        return (
            200,
            render.compare(self.double.urls, self.double.world, repo, base=base, head=head, basehead=basehead),
            [],
        )

    # --- pull requests and comments -----------------------------------------------------------------

    @staticmethod
    def _state_filter(call: Call) -> str:
        state = call.query.get("state", "open")
        if state not in {"open", "closed", "all"}:
            raise invalid("Issue", "state")
        return state

    @staticmethod
    def _sorted(call: Call, items: list[Any], sorts: frozenset[str], default_desc: bool) -> list[Any]:
        """`items` in the order of ``sort`` (``created``, ``updated``, ``comments``/``popularity`` by comment count,
        ``long-running`` like ``created``; ties by number) and ``direction`` (default ``desc`` for issues; for pull
        requests ``desc`` with ``sort=created`` only, ``asc`` otherwise, as GitHub)."""
        repo = call.the_repo
        sort = call.query.get("sort", "created")
        if sort not in sorts:
            raise invalid("Issue", "sort")
        direction = call.query.get("direction", "desc" if default_desc or sort == "created" else "asc")
        if direction not in {"asc", "desc"}:
            raise invalid("Issue", "direction")
        keys: dict[str, Callable[[Any], tuple[int, int]]] = {
            "created": lambda i: (i.created, i.number),
            "long-running": lambda i: (i.created, i.number),
            "updated": lambda i: (i.updated, i.number),
            "comments": lambda i: (repo.comment_count(i.number), i.number),
            "popularity": lambda i: (repo.comment_count(i.number), i.number),
        }
        return sorted(items, key=keys[sort], reverse=direction == "desc")

    def _r_list_pulls(self, call: Call) -> Result:
        repo = call.the_repo
        state = self._state_filter(call)
        found = [p for p in repo.pulls.values() if state in {"all", p.state}]
        if "head" in call.query:
            owner, _, branch = call.query["head"].partition(":")
            found = [p for p in found if owner.lower() == (p.source or repo).owner.lower() and p.head == branch]
        if "base" in call.query:
            found = [p for p in found if p.base == call.query["base"]]
        page, headers = self._paginate(call, self._sorted(call, found, PULL_SORTS, default_desc=False))
        world = self.double.world
        return 200, [render.pull(self.double.urls, world, repo, p, listed=True) for p in page], headers

    def _r_create_pull(self, call: Call) -> Result:
        body = call.json_body()
        repo = call.the_repo
        title, head, base = body.get("title"), body.get("head"), body.get("base")
        draft, text = body.get("draft", False), body.get("body")
        if not isinstance(title, str) or not title:
            raise Reply(422, render.validation_error("", "PullRequest", "title", code="missing_field"))
        if not isinstance(draft, bool) or (text is not None and not isinstance(text, str)):
            raise unprocessable("Invalid request.\n\nInvalid draft or body.")
        world = self.double.world
        source: Repo | None = repo
        if isinstance(head, str) and ":" in head:
            owner, _, head = head.partition(":")
            # another account's head is a branch of its fork of this repository (HOT-33)
            source = repo if owner.lower() == repo.owner.lower() else world.fork_of(repo, owner)
        if not isinstance(head, str) or source is None or source.branch(head) is None:
            raise Reply(422, render.validation_error("", "PullRequest", "head", code="invalid"))
        if not isinstance(base, str) or repo.branch(base) is None:
            raise Reply(422, render.validation_error("", "PullRequest", "base", code="invalid"))
        origin = None if source is repo else source
        if any(p.state == "open" and (p.source, p.head, p.base) == (origin, head, base) for p in repo.pulls.values()):
            message = f"A pull request already exists for {source.owner}:{head}."
            raise Reply(422, render.validation_error(message, "PullRequest"))
        head_sha, base_sha = source.branch(head), repo.branch(base)
        assert head_sha is not None
        assert base_sha is not None
        if not repo.history(head_sha, repo.ancestors(base_sha)):
            raise Reply(422, render.validation_error(f"No commits between {base} and {head}", "PullRequest"))
        pull = world.add_pull(repo, title=title, body=text, head=head, base=base, draft=draft, user=call.the_user.login)
        pull.source = origin
        payload = render.pull(self.double.urls, world, repo, pull)
        return 201, payload, [("location", payload["url"])]

    def _pull(self, call: Call) -> Any:
        found = call.the_repo.pulls.get(int(call.params["number"]))
        if found is None:
            raise not_found()
        return found

    def _r_get_pull(self, call: Call) -> Result:
        pull = self._pull(call)
        repo = call.the_repo
        kind = None if call.fault is None else call.fault.kind
        earlier = pull.mergeable_for
        if kind == "mergeable_stale" and earlier is not None:
            # GitHub still computing for a base that moved: the answer of the base commit computed last (c92f3ca0)
            return (
                200,
                render.pull(self.double.urls, self.double.world, repo, pull, known=True, base_sha=earlier[1]),
                [],
            )
        known = repo.read_mergeability(pull) and kind != "mergeable_unknown"
        return 200, render.pull(self.double.urls, self.double.world, repo, pull, known=known), []

    def _r_update_pull(self, call: Call) -> Result:
        """``PATCH …/pulls/{number}``: ``title``, ``body`` and ``state`` as GitHub takes them. GitHub ignores ``draft``
        here (only GraphQL changes it), so a request that sends it is a failure of the client."""
        pull, body = self._pull(call), call.json_body()
        if "draft" in body:
            self.double.fail(f"{call.route.key}: draft is ignored by GitHub (GraphQL changes it)")
        title = body.get("title", pull.title)
        if not isinstance(title, str) or not title:
            raise Reply(422, render.validation_error("", "PullRequest", "title", code="missing_field"))
        text = self._issue_text(body, "body") if "body" in body else pull.body
        state = body.get("state", pull.state)
        if state not in {"open", "closed"}:
            raise invalid("PullRequest", "state")
        world = self.double.world
        now = world.stamp()
        if state != pull.state:
            pull.closed = now if state == "closed" else None
        pull.title, pull.body, pull.state, pull.updated = title, text, state, now
        return 200, render.pull(self.double.urls, world, call.the_repo, pull), []

    def _pull_of_node(self, node: object) -> tuple[Repo, Pull] | None:
        """The repository and pull request of a GraphQL node id, None for an unknown one."""
        for repo in self.double.world.repos.values():
            for pull in repo.pulls.values():
                if node == render.node_id("PullRequest", pull.id):
                    return repo, pull
        return None

    def _r_graphql(self, call: Call) -> Result:
        """``POST /graphql`` (HOT-30): the two mutations of a pull request's draft state,
        ``convertPullRequestToDraft`` and ``markPullRequestReadyForReview`` with ``variables.id``, answered like GitHub:
        ``200`` with ``data`` or ``errors`` (``NOT_FOUND`` for a node the token cannot see, ``FORBIDDEN`` without the
        right to write pull requests - an App's installation token also without ``contents: write``, `DRAFT_WRITES` -,
        ``UNPROCESSABLE`` for a closed pull request), and the A38 guard's query of a pull
        request's ``reviewThreads`` (`_review_threads`). Any other query is a failure."""
        body = call.json_body()
        query, variables = body.get("query"), body.get("variables")
        answered = self._graphql_query(call, query, variables)
        if answered is not None:
            return answered
        mutation = next((name for name in GRAPHQL_MUTATIONS if isinstance(query, str) and name in query), None)
        if mutation is None or not isinstance(variables, dict):
            self.double.fail(f"{call.route.key}: unsupported GraphQL request")
            return 200, graphql_error(None, "UNSUPPORTED", "The double answers only the draft mutations."), []
        node = variables.get("id")
        found = self._pull_of_node(node)
        if found is None:
            message = f"Could not resolve to a node with the global id of '{node}'"
            return 200, graphql_error(mutation, "NOT_FOUND", message), []
        repo, pull = found
        call.params.update(owner=repo.owner, repo=repo.name)
        kind = self._mutation_refusal(call, repo)
        if kind is not None:
            return 200, graphql_error(mutation, kind, NOT_BY_INTEGRATION), []
        if pull.state != "open":
            return 200, graphql_error(mutation, "UNPROCESSABLE", "Pull request is closed"), []
        pull.draft, pull.updated = mutation == "convertPullRequestToDraft", self.double.world.stamp()
        return 200, {"data": {mutation: {"pullRequest": {"isDraft": pull.draft}}}}, []

    def _mutation_refusal(self, call: Call, repo: Repo) -> str | None:
        """The GraphQL error type of a draft mutation the token may not run on `repo` (``NOT_FOUND`` where it does not
        reach it, ``FORBIDDEN`` without pull requests at ``write`` - an App's installation token also without
        ``contents: write``, `DRAFT_WRITES`), None when it may."""
        try:
            self._check_repo_access(call)
        except Reply as refused:
            return "NOT_FOUND" if refused.status == 404 else "FORBIDDEN"
        token = call.the_token
        if token.kind == "installation" and token.reaches(repo) and not token.grants(DRAFT_WRITES):
            return "FORBIDDEN"
        return None

    def _graphql_query(self, call: Call, query: object, variables: object) -> Result | None:
        """The queries `_r_graphql` answers (`_review_threads`, `_background_pulls`, `_brief_pull`); None for any other
        request."""
        if not isinstance(query, str) or not isinstance(variables, dict):
            return None
        if "reviewThreads" in query:
            return self._review_threads(call, variables)
        if query.startswith(f"query {BACKGROUND_PULLS}("):
            return self._background_pulls(call, query, variables)
        if query.startswith(f"query {BRIEF_PULL}("):
            return self._brief_pull(call, query, variables)
        if "updateRefs(" in query:
            return self._update_refs(call, variables, leased=LEASED_RE.search(query) is not None)
        return self._more_queries(call, query, variables)

    def _update_refs(self, call: Call, variables: dict[str, Any], *, leased: bool) -> Result:
        """The mutation ``updateRefs`` as `github.rebase` sends it: one existing branch of a fork, moved by force to
        ``after`` when it is at ``before``, else refused as GitHub refuses it: nothing is moved. A query that does not
        hand ``before`` to ``beforeOid`` (not `leased`) moves the branch from wherever it is, as at GitHub."""
        name, node = variables.get("name"), variables.get("repository")
        repo = next((r for r in self.double.world.repos.values() if render.node_id("Repository", r.id) == node), None)
        if repo is None:
            return 200, graphql_error("updateRefs", "NOT_FOUND", f"Could not resolve to a node: '{node}'"), []
        moving = replace(call, route=UPDATE_REF, params={"owner": repo.owner, "repo": repo.name, "ref": str(name)})
        try:
            self._check_repo_access(moving)
            sha = self._commit_sha(moving, variables.get("after"))
            if not isinstance(name, str) or repo.parent is None or name not in repo.refs:
                raise unprocessable("no such branch of a fork")
            if leased and repo.refs[name] != variables.get("before"):
                raise unprocessable("the ref is not at the expected value")
            self._workflow_gate(moving, repo.refs[name], sha)
            self._default_branch_gate(moving, sha)
        except Reply as refused:
            kind = {403: "FORBIDDEN", 404: "NOT_FOUND"}.get(refused.status, "UNPROCESSABLE")
            return 200, graphql_error("updateRefs", kind, str(refused.payload)), []
        repo.refs[name] = sha
        repo.pushed = int(self.double.clock())
        return 200, {"data": {"updateRefs": {"clientMutationId": None}}}, []

    def _more_queries(self, call: Call, query: str, variables: dict[str, Any]) -> Result | None:
        """The CI controller's open pulls (`_ci_open_pulls`) and the hub reader's queries (`_hub_reader`)."""
        if query.startswith(f"query {CI_OPEN_PULLS}("):
            return self._ci_open_pulls(call, variables)
        if query.startswith(("query Reconcile(", "query Pull(", "query Lists(", "query MergeSettings(")):
            return self._hub_reader(call, query, variables)
        return None

    def _hub_reader(self, call: Call, query: str, variables: dict[str, Any]) -> Result:
        """The hub's pull reader (`agent_hub.pulls.graphql`, ADR-1137, ADR-1778): ``query Reconcile`` (a page of the
        open pull requests, on the first page the default branch, the open issues, the listed branches' heads and the
        IDs of the lists, their folders and their values of production, and `.github/pr-guard.json` of the default
        branch), ``query Pull`` (one pull request with its comments and its head), ``query Lists`` (blobs and trees by
        their IDs, ADR-2784) and ``query MergeSettings`` (`Repo.merge_settings`, which GitHub names here also to a
        token that only reads, #3336), with
        ``rateLimit``. The double keeps no check runs on a branch's rollup: it answers ``statusCheckRollup`` null. The
        repository is checked as the REST read of a pull request: ``null`` with ``NOT_FOUND`` or ``FORBIDDEN``. So a DEV
        or STG hub reads its synthetic repositories here with the same code as PRD."""
        owner, name = variables.get("owner"), variables.get("name")
        if not isinstance(owner, str) or not isinstance(name, str):
            self.double.fail(f"{call.route.key}: malformed hub reader query")
            return 200, graphql_error(None, "UNSUPPORTED", "The double does not answer this query."), []
        rate = {"remaining": 4999, "resetAt": iso(int(self.double.clock()) + 3600)}
        reading = replace(call, route=GET_PULL, params={"owner": owner, "repo": name, "number": "1"})
        try:
            self._check_repo_access(reading)
        except Reply as refused:
            kind = "NOT_FOUND" if refused.status == 404 else "FORBIDDEN"
            refusal = graphql_error(None, kind, "Could not resolve to a Repository.")
            return 200, {"data": {"rateLimit": rate, "repository": None}, **refusal}, []
        repo = reading.the_repo
        if query.startswith("query Pull("):
            number = variables.get("number")
            pull = repo.pulls.get(number) if isinstance(number, int) and not isinstance(number, bool) else None
            if pull is None:
                message = f"Could not resolve to a PullRequest with the number of {number}."
                errors = [{"type": "NOT_FOUND", "path": ["repository", "pullRequest"], "message": message}]
                return 200, {"data": {"rateLimit": rate, "repository": {"pullRequest": None}}, "errors": errors}, []
            node = self._hub_pull(repo, pull, variables)
            return 200, {"data": {"rateLimit": rate, "repository": {"pullRequest": node}}}, []
        if query.startswith("query Lists("):
            texts = ("list", "production")
            blobs = {key: self._hub_blob(repo, sha) for key, sha in variables.items() if key.startswith(texts)}
            trees = {key: self._hub_tree(repo, sha) for key, sha in variables.items() if key.startswith("entries")}
            found: dict[str, Any] = blobs | trees
        elif query.startswith("query MergeSettings("):
            found = {
                "mergeCommitAllowed": repo.merge_settings.get("allow_merge_commit", True),
                "squashMergeAllowed": repo.merge_settings.get("allow_squash_merge", True),
                "rebaseMergeAllowed": repo.merge_settings.get("allow_rebase_merge", True),
            }
        else:
            found = self._hub_reconcile(repo, variables)
        return 200, {"data": {"rateLimit": rate, "repository": found}}, []

    def _hub_tree(self, repo: Repo, sha: object) -> dict[str, Any] | None:
        """A folder of ``query Lists`` with its files, empty for an ID of a file; null for one the repository does not
        have."""
        try:
            entries = repo.objects.tree(str(sha))
        except ObjectError:
            return None if self._hub_blob(repo, sha) is None else {}
        return {
            "entries": [
                {"name": entry.name, "object": {} if entry.is_tree else self._hub_blob(repo, entry.sha)}
                for entry in entries
            ]
        }

    def _hub_blob(self, repo: Repo, sha: object) -> dict[str, Any] | None:
        """A blob of ``query Lists``, its text null for a binary one; null for an ID the repository does not have."""
        try:
            return {"isTruncated": False, "text": repo.objects.blob(str(sha)).decode()}
        except ObjectError:
            return None
        except UnicodeDecodeError:
            return {"isTruncated": False, "text": None}

    def _hub_listed(self, repo: Repo, pull: Pull) -> dict[str, Any]:
        """A pull request in the fields of the hub reader's list (`_LIST_FIELDS`)."""
        head = repo.head_of(pull) or ""
        known = repo.read_mergeability(pull)
        mergeable, _state = render.mergeability(repo, pull, known)
        author = self.double.world.users.get(pull.user.lower())
        merged = pull.merged_at is not None
        return {
            "number": pull.number,
            "title": pull.title,
            "isDraft": pull.draft,
            "state": "MERGED" if merged else "OPEN" if pull.state == "open" else "CLOSED",
            "createdAt": iso(pull.created),
            "updatedAt": iso(pull.updated or pull.created),
            "baseRefName": pull.base,
            "headRefName": pull.head,
            "headRefOid": head,
            "mergeable": "UNKNOWN" if mergeable is None else "MERGEABLE" if mergeable else "CONFLICTING",
            "reviewDecision": None,
            "author": None if author is None else {"__typename": author.type, "login": author.login},
            "labels": {"nodes": [{"name": label} for label in pull.labels]},
            "comments": {"totalCount": repo.comment_count(pull.number)},
            "commits": {"nodes": [{"commit": {"statusCheckRollup": None}}]},
        }

    def _hub_reconcile(self, repo: Repo, variables: dict[str, Any]) -> dict[str, Any]:
        listed = sorted((pull for pull in repo.pulls.values() if pull.state == "open"), key=lambda p: p.number)
        cursor = variables.get("cursor")
        start = int(cursor) if isinstance(cursor, str) and cursor.isdigit() else 0
        page = listed[start : start + 100]
        more = start + 100 < len(listed)
        data: dict[str, Any] = {
            "databaseId": repo.id,
            "isPrivate": repo.private,
            "pullRequests": {
                "pageInfo": {"hasNextPage": more, "endCursor": str(start + 100) if more else None},
                "nodes": [self._hub_listed(repo, pull) for pull in page],
            },
        }
        if variables.get("first") is True:
            data["defaultBranchRef"] = self._hub_default(repo, variables)
            data["issues"] = {"totalCount": sum(1 for issue in repo.issues.values() if issue.state == "open")}
            index = 0
            while isinstance(variables.get(f"branch{index}"), str):
                branch = str(variables[f"branch{index}"]).removeprefix("refs/heads/")
                tip = repo.branch(branch)
                data[f"branch{index}"] = None if tip is None else {"target": {"oid": tip, "statusCheckRollup": None}}
                index += 1
            # `<branch>:<path>`: the lists of ADR-2784, and the values of production some of them have beside them
            for name in [key for key in variables if re.fullmatch(r"(list|production)[0-9]+", key)]:
                branch, _, path = str(variables[name]).removeprefix("refs/heads/").partition(":")
                tip = repo.branch(branch)
                found = repo.objects.files(repo.tree_of(tip)).get(path) if tip is not None else None
                data[name] = None if found is None else {"oid": found.sha}
            index = 0
            while isinstance(variables.get(f"entries{index}"), str):  # `<branch>:<folder>`, ADR-3245
                branch, _, path = str(variables[f"entries{index}"]).removeprefix("refs/heads/").partition(":")
                tip = repo.branch(branch)
                found_at = None if tip is None else self._object_at(repo, repo.tree_of(tip), path)
                data[f"entries{index}"] = None if found_at is None else {"oid": found_at}
                index += 1
        if variables.get("guard") is True:
            tip = repo.branch(repo.default_branch)
            files = repo.objects.files(repo.tree_of(tip)) if tip is not None else {}
            guard = files.get(".github/pr-guard.json")
            text = None if guard is None else repo.objects.blob(guard.sha).decode("utf-8", errors="replace")
            data["guardFile"] = None if text is None else {"text": text}
        return data

    @staticmethod
    def _hub_default(repo: Repo, variables: dict[str, Any]) -> dict[str, Any] | None:
        """`defaultBranchRef` of the hub's reconciliation: the name, the tip and, for every `base<i>` the query names,
        GitHub's `compare` with that commit as the head (ADR-695 addendum of 2026-12-30); an unknown commit answers
        null, as GitHub does for a ref it cannot resolve."""
        tip = repo.branch(repo.default_branch)
        if tip is None:
            return None
        found: dict[str, Any] = {"name": repo.default_branch, "target": {"oid": tip}}
        contained = repo.ancestors(tip)
        index = 0
        while isinstance(variables.get(f"base{index}"), str):
            base = str(variables[f"base{index}"])
            if repo.objects.kind(base) != "commit":
                found[f"base{index}"] = None
            else:
                ahead = len(repo.ancestors(base) - contained)
                behind = len(contained - repo.ancestors(base))
                status = "BEHIND" if ahead == 0 else "AHEAD" if behind == 0 else "DIVERGED"
                status = "IDENTICAL" if base == tip else status
                found[f"base{index}"] = {
                    "status": status,
                    "aheadBy": ahead,
                    "baseTarget": {"oid": tip},
                    "headTarget": {"oid": base},
                }
            index += 1
        return found

    @staticmethod
    def _object_at(repo: Repo, tree: str, path: str) -> str | None:
        """The ID of the folder or file `path` below a tree, None when it has none."""
        *folders, last = path.split("/")
        found = tree
        for part in folders:
            below = next(
                (entry.sha for entry in repo.objects.tree(found) if entry.name == part and entry.is_tree), None
            )
            if below is None:
                return None
            found = below
        return next((entry.sha for entry in repo.objects.tree(found) if entry.name == last), None)

    def _hub_pull(self, repo: Repo, pull: Pull, variables: dict[str, Any]) -> dict[str, Any]:
        node = self._hub_listed(repo, pull)
        merged_by = self.double.world.users.get(pull.user.lower()) if pull.merged_at is not None else None
        _head, _base, changes, _commits = render.pull_changes(repo, pull)
        node.update(
            {
                "baseRefOid": repo.recorded_base(pull),
                "merged": pull.merged_at is not None,
                "mergedAt": None if pull.merged_at is None else iso(pull.merged_at),
                "closedAt": None if pull.closed is None else iso(pull.closed),
                # GitHub computes the diff of a new head asynchronously and answers 0 until then, which it shows as
                # the merge state `UNKNOWN` (ADR-1417 addendum of 2026-12-22, `pulls.store.changed_files_of`)
                "changedFiles": 0 if node.get("mergeable") == "UNKNOWN" else len(changes),
                "mergedBy": None if merged_by is None else {"__typename": merged_by.type, "login": merged_by.login},
            }
        )
        if variables.get("withComments") is True:
            comments = [comment for comment in repo.comments if comment.number == pull.number]
            nodes = []
            for comment in comments:
                user = self.double.world.users.get(comment.user.lower())
                nodes.append(
                    {
                        "databaseId": comment.id,
                        "createdAt": iso(comment.created),
                        "body": comment.body,
                        "author": None if user is None else {"__typename": user.type, "login": user.login},
                    }
                )
            node["allComments"] = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}
        if variables.get("withContexts") is True:
            node["head"] = {"nodes": [{"commit": {"oid": repo.head_of(pull) or "", "statusCheckRollup": None}}]}
        return node

    def _ci_open_pulls(self, call: Call, variables: dict[str, Any]) -> Result:
        """The CI controller's query of the open pull requests of a repository (`agent_runner.ci.github.
        open_pulls_query`): ``repository { databaseId pullRequests(states: OPEN, first: 100, after, orderBy: CREATED_AT
        DESC) }`` in the order and with the fields of ``GET …/pulls?state=open``, the cursor the index of the next one.
        The repository is checked as that REST read: ``null`` with ``NOT_FOUND`` or ``FORBIDDEN``."""
        owner, name, after = variables.get("owner"), variables.get("name"), variables.get("after")
        if not isinstance(owner, str) or not isinstance(name, str) or not (after is None or isinstance(after, str)):
            self.double.fail(f"{call.route.key}: malformed open pulls query")
            return 200, graphql_error(None, "UNSUPPORTED", "The double does not answer this query."), []
        reading = replace(call, route=GET_PULL, params={"owner": owner, "repo": name, "number": "1"})
        try:
            self._check_repo_access(reading)
        except Reply as refused:
            kind = "NOT_FOUND" if refused.status == 404 else "FORBIDDEN"
            return 200, {"data": {"repository": None}, **graphql_error(None, kind, BACKGROUND_REFUSED)}, []
        repo = reading.the_repo
        listed = sorted(
            (pull for pull in repo.pulls.values() if pull.state == "open"),
            key=lambda pull: (pull.created, pull.number),
            reverse=True,
        )
        start = int(after) if after is not None and after.isdigit() else 0
        page = listed[start : start + 100]
        nodes = []
        for pull in page:
            head, _base, _changes, _commits = render.pull_changes(repo, pull)
            source = pull.source or repo
            nodes.append(
                {
                    "number": pull.number,
                    "fullDatabaseId": str(pull.id),  # GraphQL's BigInt is a decimal text
                    "title": pull.title,
                    "isDraft": pull.draft,
                    "createdAt": iso(pull.created),
                    "headRefName": pull.head,
                    "headRefOid": head,
                    "baseRefName": pull.base,
                    "headRepository": {"databaseId": source.id},
                    "labels": {"pageInfo": {"hasNextPage": False}, "nodes": [{"name": label} for label in pull.labels]},
                }
            )
        more = start + 100 < len(listed)
        info = {"hasNextPage": more, "endCursor": str(start + 100) if more else None}
        found = {"databaseId": repo.id, "pullRequests": {"pageInfo": info, "nodes": nodes}}
        return 200, {"data": {"repository": found}}, []

    def _brief_pull(self, call: Call, query: str, variables: dict[str, Any]) -> Result:
        """The brief read of one pull request (`agent_runner.github.pullquery`): ``repository(owner, name) {
        pullRequest(number) }`` with its fields as GitHub answers them - ``mergeStateStatus`` REST's
        ``mergeable_state`` in upper case, ``mergeable`` computed as for ``GET …/pulls/{n}`` (the first read starts it)
        - and the repository of its head (``headRepository { databaseId }``), its head commit
        (``commits(last: 1)``) with one check suite holding the newest check run of every name (as
        ``GET …/check-runs`` lists them; no suite without a run) and its ``status`` with the newest status of every
        context (``null`` without any). The repository is checked as that REST read: ``null`` with ``NOT_FOUND`` where
        the token does not reach it, ``FORBIDDEN`` for an App's installation token without ``pull_requests`` read; a
        number without a pull request is ``null`` with ``NOT_FOUND``. An installation token without ``checks``
        (``statuses``) read gets ``null`` and a ``FORBIDDEN`` error at ``checkSuites`` (``status``), the rest
        answered. A query of another form is a failure."""
        owner, name, number = variables.get("owner"), variables.get("name"), variables.get("number")
        named = isinstance(owner, str) and isinstance(name, str)
        if not named or not isinstance(number, int) or isinstance(number, bool) or BRIEF_FIELDS not in query:
            self.double.fail(f"{call.route.key}: malformed brief query")
            return 200, graphql_error(None, "UNSUPPORTED", "The double does not answer this query."), []
        reading = replace(call, route=GET_PULL, params={"owner": str(owner), "repo": str(name), "number": str(number)})
        try:
            self._check_repo_access(reading)
        except Reply as refused:
            kind = "NOT_FOUND" if refused.status == 404 else "FORBIDDEN"
            return 200, {"data": {"repository": None}, **graphql_error(None, kind, BACKGROUND_REFUSED)}, []
        repo = reading.the_repo
        pull = repo.pulls.get(number)
        if pull is None:
            message = f"Could not resolve to a PullRequest with the number of {number}."
            error = {"type": "NOT_FOUND", "path": ["repository", "pullRequest"], "message": message}
            return 200, {"data": {"repository": {"pullRequest": None}}, "errors": [error]}, []
        mergeable, state = render.mergeability(repo, pull, repo.read_mergeability(pull))
        head, _base, _changes, _commits = render.pull_changes(repo, pull)
        token, errors = call.the_token, []
        commit: dict[str, Any] = {"oid": head}
        path = ["repository", "pullRequest", "commits", "nodes", 0, "commit"]
        if token.kind == "installation" and not token.reads("checks"):
            commit["checkSuites"] = None
            errors.append({"type": "FORBIDDEN", "path": [*path, "checkSuites"], "message": NOT_BY_INTEGRATION})
        else:
            runs = [
                {"status": run.status.upper(), "conclusion": None if run.conclusion is None else run.conclusion.upper()}
                for run in self._latest_runs(repo, head)
            ]
            page = {"hasNextPage": False}
            suites = [{"checkRuns": {"pageInfo": page, "nodes": runs}}] if runs else []
            commit["checkSuites"] = {"pageInfo": page, "nodes": suites}
        if token.kind == "installation" and not token.reads("statuses"):
            commit["status"] = None
            errors.append({"type": "FORBIDDEN", "path": [*path, "status"], "message": NOT_BY_INTEGRATION})
        else:
            contexts = [
                {"context": item.context, "state": item.state.upper()} for item in self._newest_statuses(repo, head)
            ]
            commit["status"] = {"contexts": contexts} if contexts else None
        node = {
            "number": pull.number,
            "title": pull.title,
            "state": "MERGED" if pull.merged_at is not None else "OPEN" if pull.state == "open" else "CLOSED",
            "isDraft": pull.draft,
            "url": f"{self.double.urls.web}/{repo.full_name}/pull/{pull.number}",
            "mergeable": "UNKNOWN" if mergeable is None else "MERGEABLE" if mergeable else "CONFLICTING",
            "mergeStateStatus": state.upper(),
            "headRefName": pull.head,
            "headRefOid": head,
            "headRepository": {"databaseId": (pull.source or repo).id},
            "baseRefName": pull.base,
            "baseRefOid": repo.recorded_base(pull),
            "commits": {"nodes": [{"commit": commit}] if head else []},
        }
        answer: dict[str, Any] = {"data": {"repository": {"pullRequest": node}}}
        if errors:
            answer["errors"] = errors
        return 200, answer, []

    @staticmethod
    def _latest_runs(repo: Repo, sha: str) -> list[CheckRun]:
        """The newest check run of every name of `sha` (GitHub's ``filter=latest``), in the order of their IDs."""
        newest = {item.name: item for item in repo.check_runs if item.head_sha == sha}  # kept in creation order
        return sorted(newest.values(), key=lambda item: item.id)

    @staticmethod
    def _newest_statuses(repo: Repo, sha: str) -> list[CommitStatus]:
        """The newest status of every context of `sha` (the combined status)."""
        newest: dict[str, CommitStatus] = {}
        for item in repo.statuses:
            if item.sha == sha:
                newest[item.context] = item
        return list(newest.values())

    def _background_pulls(self, call: Call, query: str, variables: dict[str, Any]) -> Result:
        """The background rounds' query of many pull requests of one repository (ADR-809 section 3,
        `agent_runner.github.pullbatch`): ``repository(owner, name)`` with one alias ``p<i>: pullRequest(number:
        $n<i>)`` each, answered with the fields the query names (`BACKGROUND_FIELDS`) as GitHub answers them - ``state``
        ``OPEN``/``CLOSED``/``MERGED``, ``mergeable`` ``MERGEABLE``/``CONFLICTING``/``UNKNOWN`` (computed as for
        ``GET …/pulls/{n}``: the first read after a move starts it), the refs' ``target`` null for a deleted branch. A
        number without a pull request is ``null`` with a ``NOT_FOUND`` error at its alias, the others are answered; the
        repository is checked as that REST read: ``null`` with ``NOT_FOUND`` where the token does not reach it,
        ``FORBIDDEN`` where it may not read it (an App's installation token without ``pull_requests`` read). A query
        of another form is a failure."""
        owner, name = variables.get("owner"), variables.get("name")
        aliases = BACKGROUND_ALIAS_RE.findall(query)
        if not isinstance(owner, str) or not isinstance(name, str) or not aliases or BACKGROUND_FIELDS not in query:
            self.double.fail(f"{call.route.key}: malformed background query")
            return 200, graphql_error(None, "UNSUPPORTED", "The double does not answer this query."), []
        # checked as the REST read of a pull request of the repository (`GET …/pulls/{n}`): `404` where the token does
        # not reach it, `403` for an App's installation token without `pull_requests` read
        reading = replace(call, route=GET_PULL, params={"owner": owner, "repo": name, "number": "1"})
        try:
            self._check_repo_access(reading)
        except Reply as refused:
            kind = "NOT_FOUND" if refused.status == 404 else "FORBIDDEN"
            return 200, {"data": {"repository": None}, **graphql_error(None, kind, BACKGROUND_REFUSED)}, []
        repo = reading.the_repo
        found: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []
        for alias, variable in aliases:
            number = variables.get(variable)
            pull = repo.pulls.get(number) if isinstance(number, int) and not isinstance(number, bool) else None
            if pull is None:
                found[alias] = None
                message = f"Could not resolve to a PullRequest with the number of {number}."
                errors.append({"type": "NOT_FOUND", "path": ["repository", alias], "message": message})
                continue
            stale = call.fault is not None and call.fault.kind == "mergeable_stale"
            found[alias] = self._pull_node(repo, pull, stale=stale)
        answer: dict[str, Any] = {"data": {"repository": found}}
        if errors:
            answer["errors"] = errors
        return 200, answer, []

    def _pull_node(self, repo: Repo, pull: Pull, *, stale: bool = False) -> dict[str, Any]:
        """One pull request of `_background_pulls` in GraphQL's form; `stale` (the fault ``mergeable_stale``): the
        ``mergeable`` of the base commit computed last, when there is one (c92f3ca0)."""
        earlier = pull.mergeable_for if stale else None
        known = True if earlier is not None else repo.read_mergeability(pull)
        mergeable, _state = render.mergeability(repo, pull, known, None if earlier is None else earlier[1])
        head, _base, changes, _commits = render.pull_changes(repo, pull)
        source = pull.source or repo
        head_tip, base_tip = source.branch(pull.head), repo.branch(pull.base)
        merged = pull.merged_at is not None
        author = self.double.world.users.get(pull.user.lower())
        return {
            "number": pull.number,
            "state": "MERGED" if merged else "OPEN" if pull.state == "open" else "CLOSED",
            "merged": merged,
            "mergeable": "UNKNOWN" if mergeable is None else "MERGEABLE" if mergeable else "CONFLICTING",
            "headRefName": pull.head,
            "headRefOid": head,
            "headRepository": {"nameWithOwner": source.full_name, "databaseId": source.id},
            "headRef": None if head_tip is None else {"target": {"oid": head_tip}},
            "baseRefName": pull.base,
            "baseRefOid": repo.recorded_base(pull),
            "baseRef": None if base_tip is None else {"target": {"oid": base_tip}},
            # GitHub's GraphQL answers an empty text as "" (REST as null) and the author's kind as its type name
            "title": pull.title,
            "body": pull.body or "",
            "changedFiles": len(changes),
            "author": {"__typename": "Bot" if author is not None and author.type == "Bot" else "User"},
        }

    def _review_threads(self, call: Call, variables: dict[str, Any]) -> Result:
        """The review threads of a pull request (the A38 guard's query): the double keeps none, so one empty page. A
        token that does not reach the repository is ``NOT_FOUND``; an App's installation token needs ``pull_requests:
        read`` (GitHub's "Permissions required for GitHub Apps"), else ``FORBIDDEN``."""
        owner, name, number = variables.get("owner"), variables.get("name"), variables.get("number")
        named = isinstance(owner, str) and isinstance(name, str)
        repo = self.double.world.repo(str(owner), str(name)) if named else None
        token = call.the_token
        if repo is None or not isinstance(number, int) or number not in repo.pulls or not token.reaches(repo):
            return 200, graphql_error(None, "NOT_FOUND", "Could not resolve to a PullRequest."), []
        if token.kind == "installation" and not token.reads("pull_requests"):
            return 200, graphql_error(None, "FORBIDDEN", "Resource not accessible by integration"), []
        threads = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}
        return 200, {"data": {"repository": {"pullRequest": {"reviewThreads": threads}}}}, []

    def _r_pull_files(self, call: Call) -> Result:
        repo = call.the_repo
        head, _, changes, _ = render.pull_changes(repo, self._pull(call))
        page, headers = self._paginate(call, changes)
        return 200, [render.file_change(self.double.urls, repo, change, head) for change in page], headers

    # --- reviews, checks, statuses and the merge (KOR-51) ---------------------------------------------

    def _r_pull_commits(self, call: Call) -> Result:
        repo, pull = call.the_repo, self._pull(call)
        head, base = repo.head_of(pull) or "", repo.branch(pull.base) or ""
        shas = repo.history(head, repo.ancestors(base)) if head and base else []
        page, headers = self._paginate(call, shas)
        # GitHub lists REST commits here (`commit.verification` nested), as compare does (FIX-03)
        world = self.double.world
        return 200, [render.commit_summary(self.double.urls, world, repo, sha) for sha in page], headers

    def _r_list_reviews(self, call: Call) -> Result:
        repo, pull = call.the_repo, self._pull(call)
        found = [item for item in repo.reviews if item.number == pull.number]
        page, headers = self._paginate(call, found)
        return 200, [render.review(self.double.urls, self.double.world, repo, item) for item in page], headers

    def _r_create_review(self, call: Call) -> Result:
        body, repo, pull = call.json_body(), call.the_repo, self._pull(call)
        event, text = body.get("event"), body.get("body", "")
        if event not in REVIEW_EVENTS or not isinstance(text, str):
            raise invalid("PullRequestReview", "event")
        head = repo.head_of(pull) or ""
        commit = body.get("commit_id", head)
        if not isinstance(commit, str) or repo.objects.kind(commit) != "commit":
            raise unprocessable("Commit not found")
        world = self.double.world
        created = Review(
            world.new_id(), pull.number, call.the_user.login, REVIEW_EVENTS[event], commit, text, world.stamp()
        )
        repo.reviews.append(created)
        return 200, render.review(self.double.urls, world, repo, created), []

    def _r_branch_rules(self, call: Call) -> Result:
        found = call.the_repo.branch_rules.get(call.params["ref"], [])
        page, headers = self._paginate(call, found)
        return 200, page, headers

    def _r_merge_pull(self, call: Call) -> Result:
        body, repo, pull = call.json_body(), call.the_repo, self._pull(call)
        method = body.get("merge_method", "merge")
        if method not in MERGE_METHODS:
            raise invalid("PullRequest", "merge_method")
        if not repo.merge_settings.get(SETTING_OF[method], True):
            raise Reply(405, render.error_body(405, SETTING_REFUSED.format(method=method)))
        if method not in merge_methods_of(repo.branch_rules.get(pull.base, [])):
            raise Reply(405, render.error_body(405, RULE_REFUSED.format(method=method)))
        head, base = repo.head_of(pull), repo.branch(pull.base)
        if pull.state != "open" or pull.draft or head is None or base is None or not repo.merges_cleanly(base, head):
            raise Reply(405, render.error_body(405, "Pull Request is not mergeable"))
        expected = body.get("sha")
        if expected is not None and expected != head:
            raise Reply(409, render.error_body(409, "Head branch was modified. Review and try the merge again."))
        self._workflow_gate(call, base, head)  # an App's merge of workflow changes needs `workflows` (ADR-681)
        world = self.double.world
        when = world.stamp()
        signature = Signature(call.the_user.name or call.the_user.login, noreply_email(call.the_user), when)
        message = f"Merge pull request #{pull.number} from {(pull.source or repo).owner}/{pull.head}"
        commit = Commit(repo.merged_tree(base, head), (base, head), signature, signature, message, None)
        sha = repo.objects.put_commit(commit)
        repo.refs[f"refs/heads/{pull.base}"] = sha
        repo.pushed = when
        pull.state, pull.merged_sha, pull.merged_at, pull.closed, pull.updated = "closed", sha, when, when, when
        return 200, {"sha": sha, "merged": True, "message": "Pull Request successfully merged"}, []

    def _commit_of(self, call: Call) -> str:
        found = call.the_repo.resolve(call.params["ref"])
        if found is None:
            raise not_found()
        return found

    def _r_list_check_runs(self, call: Call) -> Result:
        repo, sha = call.the_repo, self._commit_of(call)
        found = [item for item in repo.check_runs if item.head_sha == sha]
        if call.query.get("filter", "latest") != "all":  # GitHub's default: the newest run of every name
            found = self._latest_runs(repo, sha)
        if "check_name" in call.query:  # GitHub's filter by the exact name, on top of `filter`
            found = [item for item in found if item.name == call.query["check_name"]]
        runs = [render.check_run(self.double.urls, repo, item) for item in found]
        return 200, {"total_count": len(runs), "check_runs": runs}, []

    def _r_create_check_run(self, call: Call) -> Result:
        body, repo = call.json_body(), call.the_repo
        name, sha = body.get("name"), body.get("head_sha")
        status, conclusion = body.get("status", "queued"), body.get("conclusion")
        if not isinstance(name, str) or not name or not isinstance(sha, str) or repo.objects.kind(sha) != "commit":
            raise invalid("CheckRun", "head_sha")
        if status not in CHECK_STATUSES or (conclusion is not None and conclusion not in CHECK_CONCLUSIONS):
            raise invalid("CheckRun", "status")
        world = self.double.world
        created = CheckRun(world.new_id(), name, sha, "completed" if conclusion is not None else status, conclusion)
        token = call.the_token
        if token.kind == "installation":  # GitHub records the App whose installation token created the run
            # only a seeded App mints installation tokens, so its installation and App exist (`World.mint`)
            app = world.apps[int(world.installations[int(token.installation or 0)].app_id or 0)]
            created.app, created.app_id = app.slug, app.id
        repo.check_runs.append(created)
        return 201, render.check_run(self.double.urls, repo, created), []

    def _r_combined_status(self, call: Call) -> Result:
        repo, sha = call.the_repo, self._commit_of(call)
        found = self._newest_statuses(repo, sha)
        states = {item.state for item in found}
        state = (
            "failure" if states & {"failure", "error"} else "pending" if "pending" in states or not found else "success"
        )
        statuses = [render.commit_status(self.double.urls, repo, item) for item in found]
        return 200, {"state": state, "sha": sha, "total_count": len(statuses), "statuses": statuses}, []

    def _r_list_statuses(self, call: Call) -> Result:
        """``GET …/commits/{ref}/statuses``: every status of the commit, newest first, with its creator."""
        repo, sha = call.the_repo, self._commit_of(call)
        found = [item for item in reversed(repo.statuses) if item.sha == sha]
        page, headers = self._paginate(call, found)
        return 200, [render.commit_status(self.double.urls, repo, item, creator=True) for item in page], headers

    def _r_create_status(self, call: Call) -> Result:
        body, repo, sha = call.json_body(), call.the_repo, call.params["sha"]
        state, context, description = body.get("state"), body.get("context", "default"), body.get("description")
        if state not in STATUS_STATES or not isinstance(context, str) or repo.objects.kind(sha) != "commit":
            raise invalid("Status", "state")
        if description is not None and not isinstance(description, str):
            raise invalid("Status", "description")
        created = CommitStatus(self.double.world.new_id(), sha, context, state, call.the_user.login, description)
        repo.statuses.append(created)
        return 201, render.commit_status(self.double.urls, repo, created, creator=True), []

    # --- GitHub Actions: runs, jobs, logs and re-runs (ADR-552) -----------------------------------------

    @staticmethod
    def _run(call: Call) -> WorkflowRun:
        run_id = int(call.params["run_id"])
        for item in call.the_repo.workflow_runs:
            if item.id == run_id:
                return item
        raise not_found()

    @staticmethod
    def _job(repo: Repo, job_id: int) -> WorkflowJob:
        for run in repo.workflow_runs:
            for item in run.jobs:
                if item.id == job_id:
                    return item
        raise not_found()

    def _r_list_runs(self, call: Call) -> Result:
        """``GET …/actions/runs``: newest first, filtered by ``head_sha``."""
        repo, sha = call.the_repo, call.query.get("head_sha")
        found = [item for item in repo.workflow_runs if sha is None or item.head_sha == sha]
        found.sort(key=lambda item: (item.created, item.id), reverse=True)
        page, headers = self._paginate(call, found)
        runs = [render.workflow_run(self.double.urls, repo, item) for item in page]
        return 200, {"total_count": len(found), "workflow_runs": runs}, headers

    def _r_get_run(self, call: Call) -> Result:
        return 200, render.workflow_run(self.double.urls, call.the_repo, self._run(call)), []

    def _r_list_jobs(self, call: Call) -> Result:
        repo, run = call.the_repo, self._run(call)
        page, headers = self._paginate(call, run.jobs)
        jobs = [render.workflow_job(self.double.urls, repo, run, item) for item in page]
        return 200, {"total_count": len(run.jobs), "jobs": jobs}, headers

    def _r_job_logs(self, call: Call) -> Result:
        """``302`` to the plain text log under the double's own origin with a one-time token (GitHub sends a signed
        URL of its storage), ``410`` for a log GitHub no longer has."""
        repo = call.the_repo
        job = self._job(repo, int(call.params["job_id"]))
        if job.log is None:
            raise Reply(410, render.error_body(410, "Gone"))
        token = self.double.download_token(repo, f"job-{job.id}")
        return (
            302,
            b"",
            [("location", f"{self.double.served_url}/actions-logs/{repo.full_name}/{job.id}?token={token}")],
        )

    def _r_job_log_text(self, call: Call) -> None:
        double = self.double
        if "authorization" in call.headers:
            double.fail("job log request carries an Authorization header (credential forwarded on redirect)")
        with double.world.lock:
            repo = double.world.repo(call.params["owner"], call.params["repo"])
            if repo is None or not double.download_allowed(
                call.query.get("token", ""), repo, f"job-{call.params['job_id']}"
            ):
                raise not_found()
            log = self._job(repo, int(call.params["job_id"])).log or ""
        self._send(call.entry, 200, (log.encode("utf-8"), "text/plain; charset=utf-8"), raw=True)

    def _rerun(self, call: Call, *, failed_only: bool) -> Result:
        """A re-run: refused for a user who may only read the repository, for a run that has not finished and, of
        `failed_only`, for a run without a failed job; otherwise the jobs to run are queued and the attempt rises."""
        repo, run = call.the_repo, self._run(call)
        if repo.key in call.the_user.readonly:
            raise Reply(403, render.error_body(403, "Must have admin rights to Repository."))
        if run.status != "completed":
            raise Reply(403, render.error_body(403, "This workflow is already running"))
        failed = [job for job in run.jobs if job.status == "completed" and job.conclusion not in GOOD_CONCLUSIONS]
        jobs = failed if failed_only else run.jobs
        if not jobs:
            raise Reply(403, render.error_body(403, "This workflow run has no failed jobs to re-run"))
        for job in jobs:
            job.status, job.conclusion = "queued", None
        run.status, run.conclusion, run.run_attempt = "queued", None, run.run_attempt + 1
        return 201, {}, []

    def _r_rerun_run(self, call: Call) -> Result:
        return self._rerun(call, failed_only=False)

    def _r_rerun_failed_jobs(self, call: Call) -> Result:
        return self._rerun(call, failed_only=True)

    def _r_cancel_run(self, call: Call) -> Result:
        """``POST …/actions/runs/{id}/cancel`` (ADR-1259): ``202 {}``, the run ends ``cancelled``; ``403`` for a user
        who may only read the repository, ``409`` for a run that has finished."""
        repo, run = call.the_repo, self._run(call)
        if repo.key in call.the_user.readonly:
            raise Reply(403, render.error_body(403, "Must have admin rights to Repository."))
        if run.status == "completed":
            raise Reply(409, render.error_body(409, "Cannot cancel a workflow run that is completed."))
        run.status, run.conclusion = "completed", "cancelled"
        return 202, {}, []

    @staticmethod
    def _dispatch_ref(repo: Repo, ref: str) -> tuple[str | None, str]:
        """The commit and the run's branch name of a dispatch's ``ref`` (``_r_dispatch_workflow``)."""
        for prefix in ("refs/heads/", "refs/tags/"):
            if ref.startswith(prefix):
                return repo.refs.get(ref), ref.removeprefix(prefix)
        tag = repo.refs.get(f"refs/tags/{ref}")
        return (tag, ref) if tag is not None else (repo.branch(ref), ref)

    def _r_dispatch_workflow(self, call: Call) -> Result:
        """``POST …/actions/workflows/{workflow}/dispatches`` (ADR-1259): refused for a user who may only read the
        repository (``403``), ``422`` for a branch the repository does not have or a workflow file that is not on it
        or names no ``workflow_dispatch``; otherwise a queued run of the ref's commit (event ``workflow_dispatch``),
        answered ``200`` with its ID and URLs when the body asks ``return_run_details``, else ``204``.

        ``ref`` is resolved as git and GitHub resolve a name: ``refs/heads/x`` is branch ``x``, ``refs/tags/x`` tag
        ``x``, and a bare name a tag before a branch of the same name (git's order ``refs/tags/`` before
        ``refs/heads/``), which is why the platform names the full ref (ADR-1259)."""
        repo, workflow = call.the_repo, call.params["workflow"]
        if repo.key in call.the_user.readonly:
            raise Reply(403, render.error_body(403, "Must have admin rights to Repository."))
        body = call.json_body()
        named = body.get("ref")
        sha, branch = self._dispatch_ref(repo, named) if isinstance(named, str) else (None, "")
        if sha is None:
            raise unprocessable(f"No ref found for: {named}")
        files = repo.objects.files(repo.tree_of(sha))
        path = f".github/workflows/{workflow}"
        if path not in files or b"workflow_dispatch" not in repo.objects.blob(files[path].sha):
            raise unprocessable("Workflow does not have 'workflow_dispatch' trigger")
        run_id = max([9_000_000, *(item.id for item in repo.workflow_runs)]) + 1
        created = max([0, *(item.created for item in repo.workflow_runs)]) + 1
        run = WorkflowRun(
            run_id, workflow, sha, branch, event="workflow_dispatch", status="queued", conclusion=None, created=created
        )
        repo.workflow_runs.append(run)
        if body.get("return_run_details") is not True:
            return 204, b"", []
        urls = self.double.urls
        return (
            200,
            {
                "workflow_run_id": run_id,
                "run_url": f"{urls.api}/repos/{repo.full_name}/actions/runs/{run_id}",
                "html_url": f"{urls.web}/{repo.full_name}/actions/runs/{run_id}",
            },
            [],
        )

    def _issue_number(self, call: Call) -> int:
        """The number of an existing issue or pull request; issue comments of a repository without issues are
        ``410``."""
        number = int(call.params["number"])
        if number not in call.the_repo.pulls:
            self._issues_enabled(call)
            if number not in call.the_repo.issues:
                raise not_found()
        return number

    @staticmethod
    def _issues_enabled(call: Call) -> None:
        if not call.the_repo.has_issues:
            raise Reply(410, ISSUES_DISABLED)

    def _issue(self, call: Call) -> Issue | Pull:
        self._issues_enabled(call)
        found = call.the_repo.item(int(call.params["number"]))
        if found is None:
            raise not_found()
        return found

    def _r_list_issues(self, call: Call) -> Result:
        self._issues_enabled(call)
        repo = call.the_repo
        state = self._state_filter(call)
        items: list[Issue | Pull] = [*repo.issues.values(), *repo.pulls.values()]
        found = [i for i in items if state in {"all", i.state}]
        wanted = {name.strip().lower() for name in call.query.get("labels", "").split(",") if name.strip()}
        found = [i for i in found if wanted <= {name.lower() for name in i.labels}]
        page, headers = self._paginate(call, self._sorted(call, found, ISSUE_SORTS, default_desc=True))
        return 200, [render.issue(self.double.urls, self.double.world, repo, i) for i in page], headers

    def _r_get_issue(self, call: Call) -> Result:
        return 200, render.issue(self.double.urls, self.double.world, call.the_repo, self._issue(call)), []

    @staticmethod
    def _issue_text(body: dict[str, Any], name: str) -> str | None:
        value = body.get(name)
        if value is not None and not isinstance(value, str):
            raise not_a(name, value, "a string or null")
        return value

    def _label_names(self, call: Call, body: dict[str, Any]) -> list[str] | None:
        value = body.get("labels")
        if value is None:
            return None
        if not isinstance(value, list) or any(not isinstance(name, str) or not name for name in value):
            raise not_a("labels", value, "an array of strings")
        return self.double.world.labels(call.the_repo, value)

    def _r_create_issue(self, call: Call) -> Result:
        self._issues_enabled(call)
        body = call.json_body()
        repo = call.the_repo
        world = self.double.world
        title = body.get("title")
        if not isinstance(title, str) or not title:
            raise Reply(422, render.validation_error("", "Issue", "title", code="missing_field"))
        text = self._issue_text(body, "body")
        assignees = body.get("assignees", [])
        if not isinstance(assignees, list) or any(not isinstance(login, str) for login in assignees):
            raise not_a("assignees", assignees, "an array of strings")
        if any(login.lower() not in world.users for login in assignees):
            raise invalid("Issue", "assignees")
        labels = self._label_names(call, body) or []
        logins = [world.users[login.lower()].login for login in assignees]
        created = world.add_issue(repo, title, call.the_user.login, body=text, labels=labels, assignees=logins)
        payload = render.issue(self.double.urls, world, repo, created)
        return 201, payload, [("location", payload["url"])]

    def _r_update_issue(self, call: Call) -> Result:
        item = self._issue(call)
        body = call.json_body()
        title = body.get("title", item.title)
        if not isinstance(title, str) or not title:
            raise Reply(422, render.validation_error("", "Issue", "title", code="missing_field"))
        text = self._issue_text(body, "body") if "body" in body else item.body
        state = body.get("state", item.state)
        if state not in {"open", "closed"}:
            raise invalid("Issue", "state")
        reason = body.get("state_reason")
        if reason is not None and reason not in STATE_REASONS:
            raise invalid("Issue", "state_reason")
        labels = self._label_names(call, body)
        world = self.double.world
        now = world.stamp()
        if state != item.state:
            item.closed = now if state == "closed" else None
            reason = reason or ("completed" if state == "closed" else "reopened")
        if isinstance(item, Issue) and reason is not None:
            item.state_reason = reason
        item.title, item.body, item.state, item.updated = title, text, state, now
        if labels is not None:
            item.labels = labels
        return 200, render.issue(self.double.urls, world, call.the_repo, item), []

    def _r_add_labels(self, call: Call) -> Result:
        """`POST …/issues/{n}/labels {labels}`: the labels are added to those of the issue or pull request (ADR-1145:
        the label `ci` before the platform's Review 1); the answer is every label it carries then."""
        item = self._issue(call)
        labels = self._label_names(call, call.json_body())
        if labels is None:
            raise not_a("labels", None, "an array of strings")
        item.labels = [*item.labels, *(name for name in labels if name not in item.labels)]
        item.updated = self.double.world.stamp()
        return 200, [{"name": name} for name in item.labels], []

    def _r_list_comments(self, call: Call) -> Result:
        repo = call.the_repo
        number = self._issue_number(call)
        found = [c for c in repo.comments if c.number == number]
        page, headers = self._paginate(call, found)
        return 200, [render.comment(self.double.urls, self.double.world, repo, c) for c in page], headers

    def _r_list_timeline(self, call: Call) -> Result:
        """The issue timeline of a pull request or issue, oldest first, as the tests added it (`Repo.timeline`)."""
        number = self._issue_number(call)
        page, headers = self._paginate(call, list(call.the_repo.timeline.get(number, [])))
        return 200, page, headers

    def _r_create_comment(self, call: Call) -> Result:
        body = call.json_body()
        number = self._issue_number(call)
        text = body.get("body")
        if not isinstance(text, str) or not text:
            raise Reply(422, render.validation_error("", "IssueComment", "body", code="missing_field"))
        world = self.double.world
        created = world.add_comment(call.the_repo, number, text, call.the_user.login)
        payload = render.comment(self.double.urls, world, call.the_repo, created)
        return 201, payload, [("location", payload["url"])]

    # --- control routes -------------------------------------------------------------------------------

    def _control(self, path: str, raw: bytes, problem: BodyError | None) -> None:
        routes = {
            "/_double/state": ("GET",),
            "/_double/journal": ("GET",),
            "/_double/reset": ("POST",),
            "/_double/seed": ("POST",),
            "/_double/faults": ("GET", "POST"),
            "/_double/expect": ("POST",),
            "/_double/device": ("GET", "POST"),
            "/_double/clock": ("POST",),
            "/_double/tokens": ("POST",),
            "/_double/organizations": ("POST",),
            "/_double/commits": ("POST",),
            "/_double/merges": ("POST",),
        }
        inspect = re.match(r"^/_double/repos/([^/]+)/([^/]+)$", path)
        allowed = ("GET",) if inspect else routes.get(path)
        if allowed is None:
            self.send_json(404, {"error": "unknown control route"})
            return
        if self.command not in allowed:
            self.send_json(405, {"error": "method not allowed"}, (("allow", ", ".join(allowed)),))
            return
        if problem is not None:
            self.send_json(problem.status, {"error": problem.message})
            return
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            self.send_json(400, {"error": "body is not JSON"})
            return
        try:
            status, payload = self._control_action(path, inspect, body)
        except (SeedError, FaultError, DeviceFlowError, ObjectError) as exc:
            self.send_json(400, {"error": str(exc)})
            return
        self.send_json(status, payload)

    def _control_action(self, path: str, inspect: re.Match[str] | None, body: Any) -> tuple[int, Any]:
        double = self.double
        if inspect is not None:
            found = double.inspect(inspect.group(1), inspect.group(2))
            return (200, found) if found is not None else (404, {"error": "unknown repository"})
        actions: dict[tuple[str, str], Callable[[], Any]] = {
            ("GET", "/_double/state"): double.state,
            ("GET", "/_double/journal"): double.journal.records,
            ("POST", "/_double/reset"): self._reset,
            ("POST", "/_double/seed"): lambda: self._seed(body),
            ("GET", "/_double/faults"): double.plan.describe,
            ("POST", "/_double/faults"): lambda: self._add_faults(body),
            ("POST", "/_double/expect"): lambda: self._add_expectations(body),
            ("GET", "/_double/device"): double.device.grants,
            ("POST", "/_double/device"): lambda: double.device.control(body, self._known_login),
            ("POST", "/_double/clock"): lambda: self._advance(body),
            ("POST", "/_double/tokens"): lambda: self._tokens(body),
            ("POST", "/_double/organizations"): lambda: self._organizations(body),
            ("POST", "/_double/commits"): lambda: self._commits(body),
            ("POST", "/_double/merges"): lambda: self._merges(body),
        }
        return 200, actions[(self.command, path)]()

    def _reset(self) -> dict[str, Any]:
        self.double.reset()
        return self.double.state()

    def _seed(self, body: Any) -> dict[str, Any]:
        self.double.seed(body)
        return self.double.state()

    def _add_faults(self, body: Any) -> dict[str, Any]:
        plan = self.double.plan
        plan.add_faults([parse_fault(raw, ROUTE_KEYS) for raw in _items(_body_object(body), "faults")])
        return plan.describe()

    def _add_expectations(self, body: Any) -> dict[str, Any]:
        plan = self.double.plan
        plan.add_expectations(
            [parse_expectation(raw, ROUTE_KEYS) for raw in _items(_body_object(body), "expectations")]
        )
        return plan.describe()

    def _advance(self, body: Any) -> dict[str, Any]:
        advance = _body_object(body).get("advance")
        if isinstance(advance, bool) or not isinstance(advance, int | float) or advance < 0:
            raise FaultError("advance must be a non-negative number of seconds")
        self.double.advance(float(advance))
        return {"now": self.double.clock()}

    def _tokens(self, body: Any) -> dict[str, Any]:
        token = _body_object(body).get("revoke")
        if not isinstance(token, str):
            raise SeedError("revoke must name a token")
        with self.double.world.lock:
            self.double.world.revoke(token)
        return self.double.state()

    def _organizations(self, body: Any) -> dict[str, Any]:
        """``POST /_double/organizations``: add or change an organisation's policies (KOR-65), e.g. an owner's
        approval of the OAuth App: ``{"login": "third-org", "oauth_approved": ["<client id>"]}``."""
        with self.double.world.lock:
            found = self.double.world.set_organization(body)
        return {
            "login": found.login,
            "oauth_restricted": found.oauth_restricted,
            "oauth_approved": list(found.oauth_approved),
            "classic_forbidden": found.classic_forbidden,
        }

    def _commits(self, body: Any) -> dict[str, Any]:
        """``POST /_double/commits``: advance a branch by one commit (`World.add_commit`, KOR-48)."""
        with self.double.world.lock:
            return {"sha": self.double.world.add_commit(body)}

    def _merges(self, body: Any) -> dict[str, Any]:
        """``POST /_double/merges``: a person merges an open pull request on GitHub (`World.merge_pull`, ADR-1433)."""
        with self.double.world.lock:
            return {"sha": self.double.world.merge_pull(body), "merged": True}

    def _known_login(self, login: str) -> str | None:
        world = self.double.world
        with world.lock:
            user = world.users.get(login.lower())
            return user.login if user else None


def _body_object(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise FaultError("body must be an object")
    return body
