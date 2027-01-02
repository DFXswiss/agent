"""The hub's shared credential provider of the one GitHub App of DFX Agent (ADR-1759 sections 2 to 6).

Only the hub holds and uses the App's signing key for this path (`AGENT_HUB_DFX_APP_KEY`, a key generated for the hub
alone, never a copy of the reader's, a device's or the company record's key). Every DFX GitHub operation of the hub -
the merge writer, the coordination writes and the approval check - takes its token from here.

- **Organization and identity binding** (`verify`): access is the organization's decision, never this code's (ADR-1759
  section 1). The provider acts for one organization (`tenant`, its ID from `AGENT_HUB_CORE_REPOS_ORG`) and only while
  that organization holds the App in a company record and has chosen there the installation and the GitHub account the
  hub acts with (`binding`: `org_not_bound`, `installation_unbound`, `installation_ambiguous` otherwise). The
  installation the hub is configured with (`AGENT_HUB_DFX_APP_INSTALLATION_ID`, the operator's setting) must be exactly
  the chosen one (`installation_mismatch`, before any request): the setting alone never chooses or switches the
  installation or its account, also not after a restart. With the App JWT, `GET /app` must name exactly the App of
  `dfx_app.json` (ID and slug) and `GET /app/installations/{id}` that installation of that App, on exactly the chosen
  account (by its ID) of type Organization, not suspended. Its granted permissions are kept. A verification
  older than `VERIFY_SECONDS` is stale and is renewed before the next token; any mismatch drops every kept token and
  refuses every operation until a verification passes again (`refusal`).
- **Scope** (`RoleView.client`): an operation of `dfx_app.json`, only for the role it belongs to; only for the
  provider's organization (`cross_tenant` for any other); only for a repository of the installation's account or of a
  further installation's (`repo_outside_account`), and only for one the account's owners selected for the installation -
  GitHub refuses the token of any other (`forbidden`, `not_granted`) and the echo check refuses a token of another
  repository; no list in this code narrows or widens it (the core repository list is an inventory, never a grant). Only
  when the installation grants every permission of the operation at its level (a missing one is refused, never silently
  narrowed). A protected operation (a merge) needs an `Authorization` of exactly that repository, pull request and head.
  The rights of a workgroup and of a person (who may order a merge, which task acts on which pull request) are checked
  by the calling component before it asks (the merge orders of ADR-1433, the pull request orchestration); the provider
  is the last gate, for the organization, the installation, the repository and the operation. What the installation
  reaches as GitHub reports it (`installed_repositories`) is the merge writer's side of the organization's scope
  (ADR-1778): the writer asks for no token outside it.
- **Short-lived, least-privilege tokens**: `POST /app/installations/{id}/access_tokens` with `repositories: [<name>]`
  and exactly the operation's `permissions`; GitHub's answer must echo exactly those permissions, the selection
  `selected` and that one repository, and the token must be an installation token (`ghs_`) - anything else
  (`scope_mismatch`, `token_refused`) is never kept or used, so there is no downgrade to a personal token or another
  App. Tokens are kept in memory only, per `TokenKey` (App and role, installation, tenant, repository, permissions), and
  renewed `RENEW_MARGIN_SECONDS` before GitHub's expiry; a 401 drops the token of its key, and
  the request, of which GitHub did nothing, is sent once more with a new one. A token whose permissions
  name `workflows: write` (`UNKEPT`, the operation `merge.workflows`) is never kept: it is minted for each use - the
  one write that needs it, every request of a client made before - and forgotten, so GitHub judges the installation's
  present grant at that moment (`422`, a permission it no longer grants: `not_granted`; `403`, a suspended
  installation: `forbidden`), whatever the provider's own verifications said meanwhile (ADR-1759 section 3). Only
  `not_granted` ends a merge `workflows_permission_missing`; `forbidden` puts it back (`merging.github_writer`).
- **Withdrawn permissions** (finding 6 of Review 2 of #4187): every verification that passes - the provider's own
  (`verify`), a further installation's (`verify_further`) and the head read installation's (`verify_head_read`), each
  in the job `dfx_app.verify` every 300 seconds - drops every kept token of that installation whose permissions it no
  longer grants at their level (`_drop_withdrawn`); a verification that shows the installation suspended, missing or
  on another account drops all its tokens (`_refuse`, `_end_further`, `_refuse_head`). Every use of a kept token, also
  of a client made before, checks it against the installation's present verification (`_token`: `permission_missing`)
  and hands it out only while that verification is at most `VERIFY_SECONDS` old; the provider's own is verified again
  first (`_fresh`), another installation's is `unavailable` or `head_read_stale`. A mint keeps its token in the same
  hold of the lock as its request, and the drop runs in the hold that takes the verification, so a token GitHub gave
  before a withdrawal is never kept after the drop. A failed or unanswered verification of the provider's own or a
  further installation drops nothing and proves nothing: then `VERIFY_SECONDS` bounds every use; but a further
  installation's check takes a withdrawal GitHub showed before a listing that fails after it (`_withdraw_further`),
  and any failed verification of the head read installation ends it and drops its tokens (`_refuse_head`).
  So a kept token is dropped at the first passing verification whose
  read of the installation came after the withdrawal (normally within one interval of the job, 300 seconds, and that
  pass), and it is never handed out later than `VERIFY_SECONDS` (600 seconds) after the withdrawal, whatever
  GitHub answers meanwhile; a request it was handed to before runs to its end. It costs no request to GitHub: the
  verifications run anyway, and `_fresh` asks only when the job's verification has not passed for `VERIFY_SECONDS`.
- **No raw token leaves the provider**: a caller gets a `ScopedClient`, which sends requests with the token but has no
  attribute, repr or error that holds it. The client sends only below `/repos/<owner>/<name>/` of its repository
  (`cross_repo` otherwise), sends a write only to the paths of its operation (`WRITES`; a ref update through
  `/git/refs` only by `measuring.results`, to its one branch and with the bodies of `results.Seen`; it finishes what an
  earlier client began only as the hub's own record names it, asked again before each of its two writes and for the
  repository of its token's key, `ScopedClient.recover`, `recovery_refused`), refuses a
  commit status named like the approval check outside the role `approval` (`approval_forgery`) or like the result of a
  review of a release outside the operation `status.release` (`release_forgery`), which in turn writes only
  those (`RELEASE_CONTEXTS`, `body_refused` otherwise), sends with `run.display` only check runs that show something
  and carry no verdict's name (`agent_hub.dfx_app.display.refusal`, ADR-3794), sends with `ci.checks` only the check
  runs the hub's CI controller reports, `agent/ci` and `agent/<check>`, and no other verdict
  (`agent_hub.dfx_app.ci_checks.refusal`, `verdict_forgery`, ADR-4550), sends the text write of `pull.text`
  with exactly the field `body` (`TEXT_ONLY`, `body_refused` otherwise), and sends GraphQL only
  for an operation that allows it, a mutation only from the fixed texts of its operation (`MUTATIONS`); a protected
  operation sends only its merge (`PUT .../pulls/{number}/merge` with `sha` the authorized head) and the two queue
  mutations of ADR-1471.
- **One quota per installation**: every token of an installation shares one rate limit at GitHub, so the provider keeps
  one `RateGuard` of its own installation and one of each other one, further or head read (`guard_of`; the reader's rule
  of ADR-1137 section 3), for every mint and every request of its clients; a rate-limit answer holds every operation
  through that installation until the time GitHub names, and nothing is retried here - the callers keep their own retry
  rules (the merge executor never retries an unclear write, ADR-1660 section 4). The merge executor's writer sends its
  requests with its own client
  (`writer_token`), so the guard holds and observes only its mints. Every request names its credential, so ADR-2032 S0's
  counter counts it under it (`github_calls.identified`, the one count of the hub's requests), and every answer's rate
  headers and every held request go into the hub's meter (`agent_hub.github_budgets.hub_meter`, ADR-1914 section 2a): a
  request with an installation token under that installation (the head read installation's under its own, `_meter_of`),
  one with the App's JWT (the mints, `GET /app...`) under the App's own bucket (`app:<id>`), so the
  installation appears in the capacity view, the buckets never mix and each hold is a recorded defect.

- **Head read installation** (ADR-1778 section 9, behind the switch `head_read_installation`): the organization may
  authorize, on its company record that holds the App, one more installation of the same App on another GitHub
  account for exactly one read, the branch head the central builds read
  (`PUT /v1/github-identities/{id}/head-read-installation`, `binding.HEAD_READ_BOUND`). The provider's own
  installation, its account and every operation above stay as they are. In the job `dfx_app.verify`, after the
  provider's own verification passed and only while the switch `head_read_installation` is on, `verify_head_read`
  reads that authorization (none: nothing is kept), refuses an ambiguous one, the provider's own installation or
  account (`head_read_same_as_primary`), and requires with the App JWT that GitHub names it as an installation of
  this App on exactly the authorized account (by its ID, of type Organization), not suspended, granting the one
  operation `heads.read` (metadata and contents at read), and reads the repositories its account's owners selected
  for it with a token of metadata at read. `head_client` then gives a
  client of `heads.read` only, for the provider's organization only, only for a repository of that account that GitHub
  reports, with the same exact mint, echo check and path rules as every other client, and only while that
  verification is at most `VERIFY_SECONDS` old (`head_read_stale`). Any refusal - also a removed authorization or a
  refusal of the provider's own binding - ends it and drops its tokens at once; no other operation, role or writer
  ever reaches it.
- **Further installations** (ADR-2842): the organization may name, on the same company record, further installations of
  the same App on other GitHub accounts, through which every operation above reaches the repositories of those accounts
  (`binding.FURTHER_BOUND`). The installation of a repository is the one on its owner's account; its permissions, its
  tokens and its rate guard are its own (`guard_of`). `verify_further` checks each of them in the job `dfx_app.verify`
  after the provider's own verification, and before each answer of `installed_repositories` while one is open
  (`further_pending`): GitHub did not answer its last check, so what is kept of it may lack a repository made since, it
  had no definite result since the start, a refusal or its naming, or an earlier one of two
  checks at once contradicted the later one after it had ended, or was refused while it still asked, or a good result
  was cut by an answer that arrived after its check was sent, or not taken as a definite refusal arrived after its
  check was sent (`_take_further`).
  With the App JWT GitHub must name it as an
  installation of this App on exactly the named account (by its ID, of type Organization), not suspended, and the
  repositories its account's owners selected are read. A definite refusal, and a name the
  organization took off, end that installation alone and drop its tokens; an answer GitHub did not give
  (`TRANSIENT`) keeps the last verification, whose tokens are refused (`unavailable`) once it is older than
  `VERIFY_SECONDS`. A withdrawal GitHub showed for the installation is taken before its repositories are listed: the
  kept verification keeps only the smaller permissions and every token beyond them is dropped, so a listing that
  fails after it never brings the larger grant back (`_withdraw_further`, Review 2 of #4357).
  Nothing of a further installation refuses or holds the provider's own one, and a refusal of the
  provider's own binding ends them all.
- **The App's own webhook** (ADR-2032 S1a): `hook_page` lists the deliveries of the App's webhook with the App's JWT,
  which needs no permission and mints no token, under the same rate guard and bounds; its answers make the ledger's own
  reading of the App's JWT limit (`hook_budget`) and never the guard's. Only the job `deliveryledger.compare` calls it,
  and only while the provider is verified (`agent_hub.deliveryledger.sources`). `hook_redeliver` (S1c) asks GitHub to
  send one listed attempt again (`POST /app/hook/deliveries/{id}/attempts`) and `hook_address` reads where the
  webhook posts (`GET /app/hook/config`), `hook_content` reads one attempt with its content
  (`GET /app/hook/deliveries/{id}`, ADR-2032, amendment of 2026-12-31), sent the same way; `_send` admits each only
  under the provider's lock while it is verified and no refusal stands (`_admit_verified`), so a source kept across a
  refusal sends nothing.

Every failure is a `DfxAppError` with a `code`, GitHub's status and GitHub's own message at most; no body, header,
key or token. Nothing runs inside an Agent API request: the provider is used by the hub's jobs only (ADR-1191).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, NamedTuple, Self

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_calls, github_echo
from agent_hub.deliveryledger import listing as ledger_listing
from agent_hub.dfx_app import base_take, boundary, ci_checks, display, release_pull, results
from agent_hub.dfx_app.binding import Binding
from agent_hub.dfx_app.identity import LEVELS, Identity, Operation
from agent_hub.dfx_app.pending import Pending
from agent_hub.github_access import MAX_INSTALLED
from agent_hub.github_budgets import hub_meter
from agent_hub.http import timing
from agent_hub.pulls.github_app import (
    API_URL,
    API_VERSION,
    MAX_BODY_BYTES,
    TIMEOUT_SECONDS,
    AppCredentials,
    RateGuard,
    _bounded,
    _hold_until,
    _json,
    _rest_message,
    app_jwt,
    iso,
)

LOG = logging.getLogger("agent_hub.dfx_app")
USER_AGENT = "agent-hub-dfx-app"
VERIFY_SECONDS = 600
"""A verification older than this is stale and is renewed before the next token (`verify`)."""
RENEW_MARGIN_SECONDS = 300
"""A token is renewed this long before GitHub's `expires_at`."""
UNKEPT = ("workflows", "write")
"""The permission whose tokens are never kept (module docstring): one that names it is minted at each use, so GitHub
judges the present grant every time (ADR-1759 section 3)."""
TOKEN_PREFIX = "ghs_"
"""The prefix of an App installation token; a personal token (`ghp_`, `github_pat_`) or a user token is refused."""
_TOKEN_RE = re.compile(r"ghs_[A-Za-z0-9_.-]{1,4092}")
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_NODE_RE = re.compile(r"[A-Za-z0-9_=-]{1,100}")
"""A GraphQL node ID of a pull request (`PR_kwDO...`)."""
_SEGMENT_RE = re.compile(r"[A-Za-z0-9._-]+")
_LOGIN_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
"""A GitHub account's login."""
METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
WRITES: Mapping[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    "merge": (("PUT", re.compile(r"pulls/([0-9]{1,10})/merge")),),
    "merge.workflows": (("PUT", re.compile(r"pulls/([0-9]{1,10})/merge")),),
    "status.hub": (("POST", re.compile(r"statuses/[0-9a-f]{40}")),),
    # the result of a review of a release on its head (`agent_hub.release.record_status`): only the contexts of
    # `RELEASE_CONTEXTS` in the form of `_release_status`
    "status.release": (("POST", re.compile(r"statuses/[0-9a-f]{40}")),),
    "actions.dispatch": (("POST", re.compile(r"actions/workflows/[A-Za-z0-9._-]{1,100}/dispatches")),),
    "actions.runs": (("POST", re.compile(r"actions/runs/[0-9]{1,20}/(?:cancel|rerun|rerun-failed-jobs|approve)")),),
    # a comment and, for the coordinator's label `ci` (owner decision of 2026-12-21, `agent_hub.coordinator.writes`), an
    # added label; add-only, never a replacement (`PUT`) or a removal (`DELETE`)
    "pull.comment": (
        ("POST", re.compile(r"issues/[0-9]{1,10}/comments")),
        ("POST", re.compile(r"issues/[0-9]{1,10}/labels")),
    ),
    "approval.check": (
        ("POST", re.compile(r"check-runs")),
        ("PATCH", re.compile(r"check-runs/[0-9]{1,20}")),
    ),
    # the check runs that only show a run on the page of a pull request (ADR-3794): only the names and the form of
    # `display.refusal`, so never `agent/approval` or another verdict
    "run.display": (
        ("POST", re.compile(r"check-runs")),
        ("PATCH", re.compile(r"check-runs/[0-9]{1,20}")),
    ),
    # the check runs of the hub's CI controller (ADR-4550): only the names and the form of `ci_checks.refusal`, so never
    # `agent/approval`, `agent/light-checks` or another verdict it does not report itself
    "ci.checks": (
        ("POST", re.compile(r"check-runs")),
        ("PATCH", re.compile(r"check-runs/[0-9]{1,20}")),
    ),
    # the text of one pull request with the address of its page first (PR-2319, `agent_hub.pulls.page_link`): only the
    # field `body` (`TEXT_ONLY`), never its title, state, base or anything else of the pull request
    "pull.text": (("PATCH", re.compile(r"pulls/[0-9]{1,10}")),),
    # the commit and the pull request with the results of a measuring run (ADR-2852), only in the bodies of
    # `results.Seen.allowed`
    "measuring.results": results.WRITES,
    # the release pull request of a repository whose checks the platform runs (ADR-1316 P11a), only in the bodies of
    # `release_pull.allowed`
    "pull.release": release_pull.WRITES,
    # GitHub's merge of the base into the head of a pull request (#4680), only in the body of `base_take.allowed`
    "pull.base": base_take.WRITES,
}
"""The only write paths (below `/repos/<owner>/<name>/`) each operation may send; an operation not named writes
nothing. `tests/platform/hub/dfx_app/test_identity_file.py` keeps this table and `dfx_app.json` in step."""
TEXT_ONLY = frozenset({"pull.text"})
"""The operations whose write carries exactly the one field `body` (`ScopedClient._check_write`, `body_refused`)."""
CHECKED = frozenset({"pull.base"})
"""The operations whose write is refused `authorization_missing` without a check that runs right before the send
(`ScopedClient.request`): the hub's order may end while the token is minted (ADR-1660 section 4)."""
RELEASE_CONTEXTS = frozenset({"release record / release review", "release record / Cloudflare security review"})
"""The commit statuses the release gates of the repositories read as the results of the two reviews of a release: only
the operation `status.release` writes them, and it writes nothing else."""
_RELEASE_NAMES = frozenset(name.lower() for name in RELEASE_CONTEXTS)
ENQUEUE = (
    "mutation($id: ID!, $head: GitObjectID!) { enqueuePullRequest(input: {pullRequestId: $id, expectedHeadOid: $head})"
    " { mergeQueueEntry { id } } }"
)
DEQUEUE = "mutation($id: ID!) { dequeuePullRequest(input: {id: $id}) { mergeQueueEntry { id } } }"
"""The queue mutations of the merge writer (ADR-1471); the enqueue only with `head` the authorized head."""
READY = (
    "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id})"
    " { pullRequest { headRefOid isDraft } } }"
)
DRAFT = "mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) { clientMutationId } }"
"""The lifecycle mutations of the hub's pull request orchestration (ADR-1661, `prflow.live`), exactly as its writer
sends them (`prflow.live._READY`, `_DRAFT`): the Ready asks GitHub for the head it marked ready (ADR-1939 section 2),
a selection of the answer, no further write."""
MUTATIONS: Mapping[str, frozenset[str]] = {
    "merge": frozenset({" ".join(ENQUEUE.split()), " ".join(DEQUEUE.split())}),
    "merge.workflows": frozenset({" ".join(ENQUEUE.split()), " ".join(DEQUEUE.split())}),
    "pull.lifecycle": frozenset({" ".join(READY.split()), " ".join(DRAFT.split())}),
}
"""The only GraphQL mutations each operation may send, compared as whole texts with folded whitespace; an operation
not named sends none. No `updateRef`, `createCommitOnBranch` or `mergePullRequest` is ever among them, so no token that
holds `contents: write` moves a ref through GraphQL."""
_MUTATION_RE = re.compile(r"\bmutation\b", re.IGNORECASE)


def _folded(query: str) -> str:
    return " ".join(query.split())


def _release_status(body: Any) -> bool:
    """Whether `body` is a result of a review of a release: one of `RELEASE_CONTEXTS`, passed or failed, with the text
    and the address beside it and nothing else."""
    return (
        isinstance(body, dict)
        and set(body) == {"context", "state", "description", "target_url"}
        and all(isinstance(value, str) for value in body.values())
        and body["context"] in RELEASE_CONTEXTS
        and body["state"] in ("success", "failure")
    )


class DfxAppError(Exception):
    """A refusal of the provider or a failed call (module docstring): `code`, GitHub's `status` when there was one,
    `reset_at` (epoch seconds) of a rate limit and GitHub's `message`; never a body, header, key or token.
    `named_at` is the time GitHub's answer itself names (`Retry-After`, or the reset with no points
    left), None when `reset_at` is the client's own hold of an answer that names none.
    `unsent`: the request the caller asked for provably never left the hub - the rate guard held it, its token could
    not be had, or no connection was made; False says nothing (a timeout may come after GitHub took the request)."""

    def __init__(
        self,
        code: str,
        status: int | None = None,
        *,
        reset_at: float | None = None,
        named_at: float | None = None,
        message: str | None = None,
        unsent: bool = False,
    ) -> None:
        super().__init__(code if status is None else f"{code} ({status})")
        self.unsent = unsent
        self.code = code
        self.status = status
        self.reset_at = reset_at
        self.named_at = named_at
        self.message = message


@dataclass(frozen=True)
class DfxAppCredentials:
    """The installation's ID and the hub's own private key of the App (`AGENT_HUB_DFX_APP_*`); the key never prints."""

    installation_id: int
    key: rsa.RSAPrivateKey = field(repr=False)


def fingerprint(key: rsa.RSAPrivateKey) -> str:
    """The key's fingerprint as GitHub shows it on the App's page (`SHA256:` and the base64 of the SHA-256 of the
    public key in DER): the one way a log line or the operator names a key, never the key."""
    der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return "SHA256:" + base64.b64encode(hashlib.sha256(der).digest()).decode("ascii")


@dataclass(frozen=True)
class Authorization:
    """The independent authorization of one protected ref update: the merge executor's request of exactly this
    repository, pull request (its number and, for the merge queue's mutations, its GraphQL node ID) and pinned head
    (ADR-1660). The client sends the merge and the queue's mutations only for exactly these."""

    request_id: str
    repo: str
    number: int
    head_sha: str
    node_id: str | None = None

    def __post_init__(self) -> None:
        if (
            _SHA_RE.fullmatch(self.head_sha) is None
            or self.number <= 0
            or not self.request_id
            or (self.node_id is not None and _NODE_RE.fullmatch(self.node_id) is None)
        ):
            raise DfxAppError("authorization_mismatch")


@dataclass(frozen=True)
class TokenKey:
    """What a kept token is for: the App and the hub component's role (the principal), the installation, the tenant,
    the exact repository and the exact permission set; two keys never share a token, so two roles with the same
    permissions (the merge writer and the lifecycle writes) still hold tokens of their own."""

    app_id: int
    role: str
    installation_id: int
    tenant: str
    repo: str
    permissions: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class _Token:
    value: str = field(repr=False)
    renew_at: float


@dataclass(frozen=True)
class Account:
    """The account of the installation as GitHub names it, pinned at the first verification (module docstring)."""

    id: int
    login: str


@dataclass(frozen=True)
class Verified:
    """A passed verification: when, and the permissions the installation grants."""

    at: float
    permissions: Mapping[str, str]


@dataclass(frozen=True)
class RepositoryFacts:
    """What GitHub names of a repository in the list of an installation, beside its name; None for a fact that is
    missing or no such value."""

    github_id: int | None
    private: bool | None
    archived: bool
    default_branch: str | None
    asked_at: datetime | None = field(default=None, compare=False)
    """When the ask of GitHub that said it began, by the hub's clock; None where the reader of the list keeps none. A
    `repository` delivery the hub received later says the newer word of `archived`
    (`agent_hub.pulls.covered.repos`, ADR-4518)."""
    writes: bool | None = field(default=None, compare=False)
    """Whether the verification in force when the answer was made grants the installation the right to write contents
    and pull requests (`may_write`); None where the reader of the list knows no grant."""


WRITE_GRANT = (("contents", "write"), ("pull_requests", "write"))
"""What an installation needs to make a branch and open its pull request (`agent_hub.pulls.device_writer`)."""


def may_write(facts: Mapping[str, RepositoryFacts], granted: Mapping[str, str]) -> dict[str, RepositoryFacts]:
    """`facts` of an installation whose verification shows the permissions `granted`, each with `writes`."""
    writes = _missing(granted, WRITE_GRANT) is None
    return {name: replace(fact, writes=writes) for name, fact in facts.items()}


def _repository_facts(repo: Mapping[str, Any]) -> RepositoryFacts:
    found, private, branch = repo.get("id"), repo.get("private"), repo.get("default_branch")
    kept = isinstance(branch, str) and "\x00" not in branch and 0 < len(branch.encode(errors="replace")) <= 255
    return RepositoryFacts(
        found if type(found) is int and 0 < found < 2**63 else None,
        private if isinstance(private, bool) else None,
        repo.get("archived") is True,
        branch if kept else None,
    )


class Listed(frozenset[str]):
    """The repositories one ask of GitHub named for an installation (`DfxAppProvider._installed`), with what the same
    answer said of each beside its name (`facts`, by the name in lower case). One value, made once and never changed:
    whoever accepts the names of an ask has the facts of that ask and of no other."""

    facts: Mapping[str, RepositoryFacts]

    def __new__(cls, facts: Mapping[str, RepositoryFacts]) -> Self:
        made = super().__new__(cls, facts)
        made.facts = MappingProxyType(dict(facts))
        return made


def listed_facts(repos: frozenset[str]) -> Mapping[str, RepositoryFacts]:
    """The facts that came with these names (`Listed`); none for a set that carries none, as one that was cut down
    after its ask (`DfxAppProvider._take_further`): the facts of a repository then stay as they were last accepted."""
    return dict(getattr(repos, "facts", {}))


ENDED = frozenset({"installation_missing", "installation_suspended"})
"""The refusals in which GitHub itself said that the provider's own installation may do nothing now."""


class Reached(NamedTuple):
    """One answer of `DfxAppProvider.reach_answer`: the repositories, whether the answer may lack those of a further
    installation, the facts of exactly these repositories, each from the ask that named it, the accounts whose
    repositories or rights it may say wrongly (`DfxAppProvider._in_doubt`), and since when nothing GitHub said of the
    other ones is older (`DfxAppProvider._sure_since`; None: not told)."""

    repos: frozenset[str]
    partial: bool
    facts: Mapping[str, RepositoryFacts]
    lacking: frozenset[str] = frozenset()
    sure: float | None = None


HEAD_OPERATION = "heads.read"
"""The one operation of the head read installation (module docstring, "Head read installation")."""


@dataclass(frozen=True)
class HeadRead:
    """A passed verification of the head read installation: the installation, its account as GitHub names it, the
    permissions it grants, the repositories its account's owners selected for it and when it was verified."""

    installation_id: int
    account: Account
    permissions: Mapping[str, str]
    repos: frozenset[str]
    at: float


class Further(HeadRead):
    """A passed verification of a further installation (module docstring, "Further installations"), with the same facts
    as the head read installation's."""


TRANSIENT = frozenset(
    {"throttled", "rate_limited", "timeout", "unreachable", "unavailable", "invalid_answer", "binding_unavailable"}
)
"""The failures of a check of a further installation that are no answer of GitHub about it: its last verification stays
(module docstring, "Further installations")."""


@dataclass
class _Arrivals:
    """GitHub's answers to the checks of the further installations in the order of their arrival, whatever the number
    of their checks (Review 1 of #4443), changed only under the provider's lock: `count` the number of the last
    arrival, a withdrawal step (`_withdraw_further`) or a definite refusal (`_refusal_arrived`); `sent` per
    installation, by the number of a check whose result is not taken yet, the number of the last arrival when it was
    sent (`_ask_further`); `late` per installation, by arrival number, the ceiling that answer and every later one set
    (`_ceilings`), what a good result is cut down to when an answer arrived after its check was sent (`_late_ceiling`);
    `refused` per installation the arrival number of its last definite refusal, one number each. Only checks not older
    than the last definite result taken and the answers that arrived after one of them still waiting for its take was
    sent are kept (`_forget_late`), the ceilings never more than the levels of all permissions together."""

    count: int = 0
    sent: dict[int, dict[int, int]] = field(default_factory=dict)
    late: dict[int, dict[int, dict[str, str]]] = field(default_factory=dict)
    refused: dict[int, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Answer:
    """A REST or GraphQL answer the client passes on: the status, the JSON and GitHub's message (`_rest_message`);
    `json` false for a body that is no JSON (an empty one included), `etag` and `link` GitHub's headers of that name
    (empty without one), `size` the bytes of the body as it arrived (what a kept answer counts in the reader's ETag
    cache, `agent_hub.pulls.github_app.KeptAnswers`), `location` where a redirect points, which the client never
    follows: it may open a private repository to whoever holds it (`measuring.source`), so no repr shows it."""

    status: int
    data: Any
    message: str | None = None
    json: bool = True
    etag: str = ""
    link: str = ""
    size: int = 0
    location: str = field(default="", repr=False)


def _account(value: object) -> Account | None:
    """The installation's account of GitHub's answer: an Organization with an ID and a login; None otherwise."""
    if not isinstance(value, dict) or value.get("type") != "Organization":
        return None
    account_id, login = value.get("id"), value.get("login")
    if type(account_id) is not int or account_id <= 0 or not isinstance(login, str):
        return None
    if _LOGIN_RE.fullmatch(login) is None:
        return None
    return Account(account_id, login)


def _reading(headers: httpx.Headers, now: float) -> tuple[int, float] | None:
    """The remaining points and the reset (at most `MAX_WAIT_SECONDS` ahead) an answer names, None without both."""
    remaining, reset = headers.get("x-ratelimit-remaining", ""), headers.get("x-ratelimit-reset", "")
    found = remaining + reset
    if not (remaining.isdigit() and reset.isdigit() and found.isascii() and len(found) <= 30):
        return None
    return int(remaining), _bounded(float(reset), now)


def _repo_parts(repo: str) -> tuple[str, str]:
    owner, separator, name = repo.partition("/")
    if (
        not separator
        or _SEGMENT_RE.fullmatch(owner) is None
        or _SEGMENT_RE.fullmatch(name) is None
        or owner in (".", "..")
        or name in (".", "..")
    ):
        raise DfxAppError("repo_outside_scope")
    return owner, name


class DfxAppProvider:
    """The provider of one hub process (module docstring). Thread-safe: the hub's jobs run in threads."""

    _own_open = False
    """GitHub gave no definite answer when the provider's own installation was to be verified again after it told of a
    change (`renew`): the permissions in force may be older than that change."""
    _further_unread = False
    """The organization's list of further installations could not be read since the last one in force (`_open_named`):
    it may name one that list does not."""

    def __init__(
        self,
        credentials: DfxAppCredentials,
        identity: Identity,
        *,
        tenant: str,
        origin: str,
        binding: Callable[[str, int], Binding | None],
        head_read: Callable[[str, int], Binding | None] | None = None,
        further: Callable[[str, int], tuple[Binding, ...]] | None = None,
        pending: Pending | None = None,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        api_url: str = API_URL,
    ) -> None:
        if not boundary.production(origin):
            # the containment of real credentials (ADR-1759 section 0): refused before any request
            raise DfxAppError("environment_refused")
        self._credentials = credentials
        self._app = AppCredentials(identity.app_id, credentials.installation_id, credentials.key)
        self.identity = identity
        self.approval_names = frozenset(name.lower() for name in identity.approval_names)
        self.tenant = tenant
        # `pending` is the hub's record of the refreshes that are still open (`ScopedClient.recover`); None: no record
        self._binding, self._pending = binding, pending
        self._head_binding = head_read
        self._head: HeadRead | None = None
        self._head_refusal: str | None = None
        self._further_binding = further
        self._further: Mapping[int, Further] = {}
        """The verified further installations by their ID (module docstring, "Further installations"). Never changed in
        place: every change puts a new mapping here under the lock, so `further_on` reads it without the lock."""
        self._further_open: frozenset[int] | None = None
        """The named installations whose last check has no definite result, or whose checks at once contradicted each
        other (`_take_further`); None while no list was read since the provider's own binding was last refused
        (`further_pending`)."""
        self._further_naming = threading.Lock()
        """Held by `verify_further` while it reads the organization's list and takes it, never during a request to
        GitHub: the list read last is the list in force. Only the hub's jobs wait for it."""
        self._further_named: Mapping[int, int] = {}
        """The list in force: the account's ID by the ID of each installation the organization names."""
        self._further_asks: dict[int, int] = {}
        """The number of the last check of each further installation, given before it asks GitHub."""
        self._further_decided: dict[int, int] = {}
        """The number of the last check whose definite result was taken, or the next one's when the organization took
        the installation off its list: the result of an earlier check comes too late."""
        self._further_reads: dict[int, dict[int, dict[str, str]]] = {}
        """Per installation, by the number of a check, the ceiling its answer of GitHub and every newer one set
        (`_withdraw_further`, `_ceilings`): what a good result of an older check is cut down to (`_take_further`, Review
        2 of #4420). Only answers newer than the last definite result taken, and never more than the levels of all
        permissions together."""
        self._arrivals = _Arrivals()
        """The order of arrival of GitHub's answers to the checks of the further installations (`_take_further`)."""
        self._guards: dict[int, RateGuard] = {}
        """The rate guard of each other installation than the provider's own, a further one or the head read one
        (`guard_of`), made with its first request and kept over its verifications."""
        self._refusals = self._refusals_before = 0
        """How often the provider's own binding was refused (`_refuse`), now and when the last verification of the own
        installation began. A check of another installation that saw it change is dropped (`verify_head_read`,
        `verify_further`). While both are the same, a refusal that stands is one from before, and that verification had
        no definite answer (`renew`, `ended`)."""
        self._account: Account | None = None
        self._clock = clock
        self._http = github_calls.counted(  # every request counted (ADR-2032 S0); the client is as before
            httpx.Client(
                base_url=api_url,
                timeout=TIMEOUT_SECONDS,
                transport=transport,
                follow_redirects=False,
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": API_VERSION,
                    "User-Agent": USER_AGENT,
                },
            ),
            github_calls.DFX_APP,
        )
        self.guard = RateGuard()
        self._ledger_hold = 0.0
        """Until when a rate limit answer to a request of the ledger holds the ledger's requests (`_send`)."""
        self._ledger_reading: tuple[int, float] | None = None
        """The remaining points and the reset of the App's JWT limit as the ledger's own last answer named them."""
        self.meter_identity = hub_meter.identity_of(self._app.installation_id)
        """The installation as the hub's meter names it (`hub_meter`, ADR-1914 section 2a)."""
        self.app_meter_identity = hub_meter.app_identity_of(self._app.app_id)
        """The App's own bucket in the hub's meter: every answer to a request with the App's JWT (`_send(app=True)`)."""
        self._lock = threading.RLock()
        self._tokens: dict[TokenKey, _Token] = {}
        self._verified: Verified | None = None
        self._refusal: str | None = None
        self.key_fingerprint = fingerprint(credentials.key)

    def __repr__(self) -> str:
        return f"DfxAppProvider(app_id={self._app.app_id}, installation_id={self._app.installation_id})"

    # --- the state -------------------------------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """The provider's state from memory (no read): `verified` with its time, `refused` with the code, or
        `unverified`; with the App, the installation, the key's fingerprint and the rate guard's state."""
        now = self._clock()
        state = "verified" if self._verified is not None else "refused" if self._refusal is not None else "unverified"
        found: dict[str, Any] = {
            "dfx_app": state,
            "app_id": self._app.app_id,
            "installation_id": self._app.installation_id,
            "key_fingerprint": self.key_fingerprint,
            "quota": self.guard.state(now),
        }
        if self._account is not None:
            found["account_id"] = self._account.id
        if self._verified is not None:
            found["verified_at"] = iso(self._verified.at)
        if self._refusal is not None:
            found["code"] = self._refusal
        return found

    def ready(self) -> bool:
        """Whether the provider can give tokens now, from memory only (no socket, network or database read): a
        verification passed and no refusal stands since (`verify`). Before the first verification of a process, after
        a refusal (a removed, missing or changed binding, another App or installation, a revoked key) it is False until
        a verification of the background job `dfx_app.verify` passes again, so the merge executor claims nothing
        meanwhile (`merging.github_writer.AppWriter.available`). A verification that has gone stale stays ready: the
        next token verifies again first (`_fresh`) and refuses if the binding no longer holds.
        One read of one reference without the provider's lock, which `verify` and `_token` hold during their requests
        to GitHub: a request path (`agent_hub.operations.readying.writes_for`) asks here, so it never waits for GitHub
        (ADR-1191). `_refuse` clears `_verified`, so a refusal never stands beside a verification."""
        return self._verified is not None

    def paused(self) -> bool:
        """Whether the rate guard holds every request now (a rate limit GitHub answered, or too few points left), from
        memory only: a caller that can wait sends nothing meanwhile (`agent_hub.prflow.full_writer`)."""
        return not self.guard.admits(self._clock())

    def kept_keys(self) -> frozenset[TokenKey]:
        """The keys of the tokens kept now (for the tests of isolation; never the tokens)."""
        with self._lock:
            return frozenset(self._tokens)

    # --- the calls -------------------------------------------------------------------------------------------------

    def _meter_of(self, app: bool, installation: int | None) -> str | None:
        """The meter's identity of a request: the App's own bucket for one with the App's JWT (`app`), else the
        installation whose token it carries - `installation`, the head read installation's for its requests, or the
        provider's own - so two installations never share a word in the capacity view."""
        if app:
            return self.app_meter_identity
        if installation is None or installation == self._app.installation_id:
            return self.meter_identity
        return hub_meter.identity_of(installation)

    def guard_of(self, installation: int | None) -> RateGuard:
        """The rate guard of a request for `installation`, also of the App's JWT for it: the provider's (`guard`) for
        its own installation, else one of that installation's own, also before any verification of it passed. So neither
        a reading nor a hold of another installation ever holds or releases the provider's own one."""
        if installation is None or installation == self._app.installation_id:
            return self.guard
        found = self._guards.get(installation)
        return found if found is not None else self._guards.setdefault(installation, RateGuard())

    def head_guard(self) -> RateGuard:
        """The rate guard of the head read installation, from memory; one without a reading while none is verified."""
        head = self._head  # read once: another thread may end it meanwhile
        return RateGuard() if head is None else self.guard_of(head.installation_id)

    def guards(self) -> dict[int, RateGuard]:
        """The rate guard of every installation the provider sent a request for, its own always, from memory: what the
        hub and the mirror process tell each other of the quota they share (`agent_hub.mirror.quota`, ADR-4716)."""
        return {**dict(self._guards), self._app.installation_id: self.guard}

    @property
    def ledger_hold(self) -> float:
        """Until when a rate limit answer holds the requests of the ledger (`_send`), 0 without one."""
        return self._ledger_hold

    def hold_ledger(self, until: float) -> None:
        """Hold the ledger's requests until `until` at least: a rate limit another process of the hub was answered."""
        self._ledger_hold = max(self._ledger_hold, until)

    def _admitted(self, resource: str = hub_meter.CORE, *, app: bool = False, installation: int | None = None) -> None:
        now = self._clock()
        guard = self.guard_of(installation)
        if not guard.admits(now):
            until = guard.paused_until(now)
            self.held(resource, until, now, app=app, installation=installation)
            raise DfxAppError("throttled", reset_at=until, unsent=True)

    def held(
        self, resource: str, until: float | None, now: float, *, app: bool = False, installation: int | None = None
    ) -> None:
        """A request held for the quota, measured in the hub's meter (`hub_meter`, lane `read`, ADR-1914 section 2a):
        the installation's (`_meter_of`), or with `app` one with the App's JWT, the App's own (`app_meter_identity`);
        the reader over this provider (`reader_app.ReaderApp`) measures its holds here too."""
        wait = 0.0 if until is None else until - now
        hub_meter.METER.held(self._meter_of(app, installation), resource, lane=hub_meter.READ, seconds=wait)

    def _observe(
        self,
        headers: httpx.Headers,
        *,
        resource: str = hub_meter.CORE,
        app: bool = False,
        installation: int | None = None,
        status: int | None = None,
    ) -> None:
        """Take an answer's rate headers into the hub's meter and, under the resource they name (`resource` when they
        name none), into the guard of the installation. An answer to a request with the App's JWT (`app`) names the
        App's own bucket, also `core`: the guard keeps it apart (`RateGuard.windows`), so it never stands for the
        installation's quota. Neither takes those of a `401`, which may be another bucket's
        (`hub_meter.Meter.headers`)."""
        identity = self._meter_of(app, installation)
        # GitHub's word (none of a `401`); S0 counted the request
        hub_meter.METER.headers(identity, headers, default=resource, status=status)
        if status == 401:
            return

        def number(name: str) -> int | None:
            value = headers.get(name)
            return int(value) if value is not None and value.isdigit() and len(value) <= 15 else None

        remaining, reset = number("x-ratelimit-remaining"), number("x-ratelimit-reset")
        now, named = self._clock(), hub_meter.resource_of(headers.get("x-ratelimit-resource"), resource)
        self.guard_of(installation).observe(
            remaining,
            # at most `MAX_WAIT_SECONDS` ahead, as the reader App's client takes it: an absurd reset never reaches
            # a reader's state (`iso`, `datetime.fromtimestamp`)
            None if reset is None else _bounded(float(reset), now),
            github_calls.APP if app else named,
            now=now,
            limit=number("x-ratelimit-limit"),
        )

    def _exchange(
        self,
        method: str,
        path: str,
        headers: Mapping[str, str],
        json: Any,
        params: Mapping[str, str | int] | None,
        *,
        identity: str | None = None,
    ) -> tuple[int, httpx.Headers, bytes]:
        """One request with bounded time and size, naming `identity`, the credential it spends, so ADR-2032 S0's counter
        counts it there (`github_calls.identified`; the meter counts no request, `hub_meter`): the connect, the send,
        the wait for the headers and the wait for each piece of the body are each bounded by the client's
        `TIMEOUT_SECONDS` (httpx's timeout per phase), and the
        body as a whole by one deadline of `TIMEOUT_SECONDS` from the request's start, checked after each piece, so a
        body that trickles ends with `timeout` instead of lasting as long as its pieces keep coming. The body is read
        piece by piece and refused as soon as it passes `MAX_BODY_BYTES`, never held whole first. A timeout is
        `timeout`, a connection that fails `unreachable`, a body that does not fit its encoding or its bound
        `invalid_answer` - always the provider's own error, never one of `httpx`. It runs only in the hub's jobs, never
        in an Agent API request (ADR-1191)."""
        deadline = time.monotonic() + TIMEOUT_SECONDS
        body = bytearray()
        try:
            with (
                timing.outbound_call(),
                self._http.stream(
                    method,
                    path,
                    headers=dict(headers),
                    json=json,
                    params=dict(params or {}),
                    extensions=github_calls.identified(identity),
                ) as answer,
            ):
                for chunk in answer.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BODY_BYTES:
                        raise DfxAppError("invalid_answer", answer.status_code)
                    if time.monotonic() > deadline:
                        raise DfxAppError("timeout")
                read = bytes(body)
                github_echo.ECHO.read(answer, read)  # a write's answer, read, to the echo of ADR-2032 S1b; never raises
                return answer.status_code, answer.headers, read
        except (httpx.ConnectTimeout, httpx.PoolTimeout):  # no connection, so nothing was sent
            raise DfxAppError("timeout", unsent=True) from None
        except httpx.TimeoutException:
            raise DfxAppError("timeout") from None
        except httpx.ConnectError:
            raise DfxAppError("unreachable", unsent=True) from None
        except httpx.TransportError:
            raise DfxAppError("unreachable") from None
        except httpx.HTTPError:  # a body that does not fit its content-encoding, and every other error of httpx
            raise DfxAppError("invalid_answer") from None

    def _send(
        self,
        method: str,
        path: str,
        authorization: str,
        *,
        json: Any = None,
        params: Mapping[str, str | int] | None = None,
        etag: str | None = None,
        app: bool = False,
        installation: int | None = None,
        ledger: bool = False,
        verified: bool = False,
    ) -> tuple[int, httpx.Headers, bytes]:
        """One request; `app` marks one with the App's JWT, whose answer the meter takes as the App's own bucket, and
        `installation` the installation it is for when that is not the provider's own (`_meter_of`, `guard_of`). A
        request of the ledger (`ledger`, `hook_page`) waits also for the ledger's own hold; its answer goes to the meter
        and to the ledger's own reading of the App's JWT limit (`_ledger_reading`), never to the guard, and a rate limit
        answer to it holds only the ledger (`_ledger_hold`) (ADR-2032 S1a, the App's budget). A request of `verified`
        (S1c's `hook_redeliver` and `hook_address`) is admitted last, right before it is sent (`_admit_verified`)."""
        resource = hub_meter.GRAPHQL if path == "/graphql" else hub_meter.CORE
        self._admitted(resource, app=app, installation=installation)
        if ledger and self._ledger_hold > self._clock():
            raise DfxAppError("throttled", reset_at=self._ledger_hold, unsent=True)
        headers = {"Authorization": authorization}
        if etag:
            headers["If-None-Match"] = etag
        if verified:
            self._admit_verified()
        status, answer_headers, body = self._exchange(
            method, path, headers, json, params, identity=self._meter_of(app, installation)
        )
        now = self._clock()
        until = _hold_until(status, answer_headers, body, now)
        limited = until is not None and status in (403, 429)
        if ledger:
            hub_meter.METER.headers(self._meter_of(app, installation), answer_headers, default=resource, status=status)
            self._ledger_reading = _reading(answer_headers, now) or self._ledger_reading
        else:
            self._observe(answer_headers, resource=resource, app=app, installation=installation, status=status)
        if until is not None and limited:
            if ledger:
                self._ledger_hold = max(self._ledger_hold, until)
            else:
                self.guard_of(installation).hold(until)
                self.held(resource, until, now, app=app, installation=installation)
            named = ledger_listing.answered(status, answer_headers, now).retry_at
            raise DfxAppError("rate_limited", status, reset_at=until, named_at=named, message=_rest_message(body))
        return status, answer_headers, body

    def _admit_verified(self) -> None:
        """Admit a request of S1c only while the provider is verified and no refusal stands, decided under the
        lock of `_refuse` and `verify`, so no request is admitted after a refusal; else the refusal's code,
        `unverified` before any verification.
        The lock is taken without waiting and released before the request leaves: while another thread holds the
        provider's lock - a verification or a token mint during its GitHub requests, or briefly any other use of the
        provider, such as a kept token's lookup - nothing is admitted (`provider_busy`), so the pass's deadline and
        its reading of the address are never passed by a wait here.
        A request admitted before a refusal is sent and runs to its end."""
        if not self._lock.acquire(blocking=False):
            raise DfxAppError("provider_busy")
        try:
            if self._verified is None or self._refusal is not None:
                raise DfxAppError(self._refusal or "unverified")
        finally:
            self._lock.release()

    def _app_get(self, path: str, installation: int | None = None) -> tuple[int, Any]:
        status, _headers, body = self._send(
            "GET", path, f"Bearer {app_jwt(self._app, self._clock())}", app=True, installation=installation
        )
        return status, _json(body)

    # --- the identity ----------------------------------------------------------------------------------------------

    def _refuse(self, code: str, status: int | None = None) -> DfxAppError:
        with self._lock:
            self._verified = None
            self._refusal = code
            self._refusals += 1
            self._tokens.clear()
            # the other installations act only under the organization's binding of the App: they end with it
            self._head, self._head_refusal = None, code
            self._further = {}
            self._further_open, self._own_open, self._further_unread = None, False, False
        return DfxAppError(code, status)

    def verify(self) -> Verified:
        """Bind the key to the organization, the App of `dfx_app.json` and its installation (module docstring); on any
        mismatch every kept token is dropped and every operation refused until a verification passes again."""
        identity = self.identity
        with self._lock:
            self._refusals_before = self._refusals
            try:
                bound = self._binding(self.tenant, identity.app_id)
            except Exception:  # a failed read of the binding is no binding; nothing of it is named
                raise DfxAppError("binding_unavailable") from None
            if bound is None:
                raise self._refuse("org_not_bound")
            if bound.ambiguous:
                raise self._refuse("installation_ambiguous")
            if bound.installation_id is None or bound.account_id is None:
                raise self._refuse("installation_unbound")
            if bound.installation_id != self._app.installation_id:
                # the operator's setting never chooses or switches the installation: the organization's choice does
                raise self._refuse("installation_mismatch")
            status, app = self._app_get("/app")
            if status == 401:
                raise self._refuse("unauthorized", status)
            if status != 200 or not isinstance(app, dict):
                raise DfxAppError("unavailable" if status >= 500 else "invalid_answer", status)
            if app.get("id") != identity.app_id or app.get("slug") != identity.slug:
                raise self._refuse("identity_mismatch", status)
            asked = self._clock()  # the verification's time: before GitHub is asked for the permissions (`Verified.at`)
            status, found = self._app_get(f"/app/installations/{self._app.installation_id}")
            if status == 404:
                raise self._refuse("installation_missing", status)
            if status != 200 or not isinstance(found, dict):
                raise DfxAppError("unavailable" if status >= 500 else "invalid_answer", status)
            account = _account(found.get("account"))
            permissions = found.get("permissions")
            if (
                found.get("id") != self._app.installation_id
                or found.get("app_id") != identity.app_id
                or account is None
                or account.id != bound.account_id
                or found.get("target_type") != "Organization"
                or not isinstance(permissions, dict)
            ):
                raise self._refuse("installation_mismatch", status)
            if found.get("suspended_at") is not None:
                raise self._refuse("installation_suspended", status)
            verified = Verified(asked, {str(k): str(v) for k, v in permissions.items()})
            self._account, self._verified, self._refusal = account, verified, None
            self._own_open = False
            self._drop_withdrawn(self._app.installation_id, verified.permissions)
            return verified

    def renew(self) -> bool:
        """Verify the provider's own installation and the further ones again now, after GitHub told of a change of an
        installation: a grant the organization accepted counts at once, not when the verification in force grows old.
        Whether GitHub or the binding gave a definite result for the own one now, a refusal included, never one that
        stands from before; a further one that fails is asked again as always (`further_pending`). Without a definite
        result nothing in force is known to hold what GitHub told of, so the own installation and every further one stay
        in doubt until their next check (`_in_doubt`, Review 1 of #5708). Used by the hub's jobs only, never in a
        request."""
        try:
            self.verify()
        except DfxAppError:
            with self._lock:
                definite = self._refusals != self._refusals_before
                if not definite:
                    self._own_open = True
                    self._open_named()
                return definite
        with contextlib.suppress(DfxAppError):
            self.verify_further()
        return True

    def ended(self) -> str | None:
        """The account, in lower case, whose installation GitHub said is removed or suspended (`ENDED`), from memory;
        empty where no verification named the account before, None while the last verification had no such word: a
        failure of GitHub, also after a refusal, or a binding the hub refuses, says nothing of the installation's
        rights now."""
        with self._lock:
            if self._refusal not in ENDED or self._refusals == self._refusals_before:
                return None
            return "" if self._account is None else self._account.login.lower()

    def _fresh(self) -> Verified:
        with self._lock:
            verified = self._verified
            if verified is None or self._clock() - verified.at > VERIFY_SECONDS:
                return self.verify()
            return verified

    # --- the tokens ------------------------------------------------------------------------------------------------

    def role(self, role: str) -> RoleView:
        """The view of one role: it reaches only the operations of `role` (`dfx_app.json`). The hub's start hands each
        component the view of its own role only, so a writer never holds the approval role's operations."""
        if role not in {operation.role for operation in self.identity.operations.values()}:
            raise DfxAppError("role_refused")
        return RoleView(self, role)

    def _client(
        self, role: str, name: str, repo: str, *, tenant: str, authorization: Authorization | None
    ) -> ScopedClient:
        found = self.identity.operations.get(name)
        if found is not None and found.protected:  # refused before any request
            if authorization is None:
                raise DfxAppError("authorization_missing")
            if authorization.repo.lower() != repo.lower():
                raise DfxAppError("authorization_mismatch")
        if tenant != self.tenant:  # another organization is refused before any request
            raise DfxAppError("cross_tenant")
        self._fresh()
        operation, canonical = self._scope(role, name, repo, tenant)
        key = self._grant(operation, canonical, tenant)
        return ScopedClient(self, operation, canonical, key, authorization)

    def writer_token(self, name: str, repo: str, *, tenant: str) -> tuple[str, TokenKey]:
        """A token of the writer's operation `name` for one repository of the organization's installations, for
        the hub's own merge writer (`agent_hub.dfx_app.tokens.HubTokens`, ADR-1759 section 7), for the organization
        that asked (`tenant`, the merge request's organization): only the role `writer`, only the provider's
        organization (`cross_tenant` before any request otherwise), with every check of `RoleView.client` but the
        client's own path rules, which the merge executor's writer keeps itself (the pinned head as GitHub's expected
        head SHA, ADR-1660). Never offered to another role."""
        if tenant != self.tenant:
            raise DfxAppError("cross_tenant")
        self._fresh()
        operation, canonical = self._scope("writer", name, repo, tenant)
        key = self._grant(operation, canonical, tenant)
        return self._token(key), key

    def _scope(self, role: str, name: str, repo: str, tenant: str) -> tuple[Operation, str]:
        operation = self.identity.operations.get(name)
        if operation is None:
            raise DfxAppError("unknown_operation")
        if operation.role != role:
            raise DfxAppError("role_refused")
        if tenant != self.tenant:
            raise DfxAppError("cross_tenant")
        owner, repo_name = _repo_parts(repo)
        _installation, login = self._installation_on(owner)
        return operation, f"{login}/{repo_name.lower()}"  # GitHub's names ignore case

    def _installation_on(self, owner: str) -> tuple[int, str]:
        """The installation on the account `owner` and that account's login as GitHub names it: the provider's own or a
        verified further one, else `repo_outside_account`."""
        account = self._account
        if account is None:
            raise DfxAppError("unverified")
        if owner.lower() == account.login.lower():
            return self._app.installation_id, account.login
        found = self.further_on(owner)
        if found is None:
            raise DfxAppError("repo_outside_account")
        return found.installation_id, found.account.login

    def _grant(self, operation: Operation, canonical: str, tenant: str) -> TokenKey:
        permissions = self._fresh().permissions
        installation_id, _login = self._installation_on(canonical.partition("/")[0])
        if installation_id != self._app.installation_id:
            permissions = self._current_further(installation_id).permissions
        for permission, level in operation.permissions.items():
            if LEVELS.get(permissions.get(permission, ""), 0) < LEVELS[level]:
                raise DfxAppError("permission_missing", message=permission)
        key = TokenKey(
            self._app.app_id,
            operation.role,
            installation_id,
            tenant,
            canonical.lower(),
            tuple(sorted(operation.permissions.items())),
        )
        if _kept(key):  # a token that is never kept is minted at its use, not here as well (`UNKEPT`)
            self._token(key)
        return key

    def _token(self, key: TokenKey) -> str:
        """The token of `key`, kept or minted for its repository and permissions alone, whatever a client says by then.
        Every use passes here, also of a client made before: while the binding is
        refused nothing is answered, a stale binding is verified again before a kept token is handed out or a new one
        is minted, and a token whose permissions the installation's present verification no longer grants is dropped
        and refused `permission_missing` (module docstring, "Withdrawn permissions"). A token of `UNKEPT` is minted at
        every call and never kept (module docstring)."""
        with self._lock:
            if self._refusal is not None:
                raise DfxAppError(self._refusal)
            # every use of a kept token, also of a client made before, holds only while the installation's present
            # verification grants its permissions (module docstring, "Withdrawn permissions")
            missing = _missing(self._granted_now(key.installation_id), key.permissions)
            if missing is not None:
                self._tokens.pop(key, None)
                raise DfxAppError("permission_missing", message=missing)
            kept = self._tokens.get(key)
            if kept is not None and self._clock() < kept.renew_at:
                return kept.value
            self._tokens.pop(key, None)
            self._fresh()
            name, permissions = _repo_parts(key.repo)[1], dict(key.permissions)
            status, _headers, body = self._send(
                "POST",
                f"/app/installations/{key.installation_id}/access_tokens",
                f"Bearer {app_jwt(self._app, self._clock())}",
                json={"repositories": [name], "permissions": permissions},
                app=True,
                installation=key.installation_id,
            )
            if status == 401:
                raise DfxAppError("unauthorized", status)
            if status in (403, 404, 422):
                # 422: the installation grants not this scope - a repository the organization did not select for it,
                # or a permission it does not hold; the organization's decision, never widened or narrowed here
                raise DfxAppError("not_granted" if status == 422 else "forbidden", status, message=_rest_message(body))
            if status != 201:
                raise DfxAppError("unavailable" if status >= 500 else "refused", status)
            found = _json(body)
            if not isinstance(found, dict):
                raise DfxAppError("invalid_answer", status)
            token, expires = found.get("token"), found.get("expires_at")
            if not isinstance(token, str) or _TOKEN_RE.fullmatch(token) is None:
                raise DfxAppError("token_refused", status)
            if (
                found.get("permissions") != permissions
                or found.get("repository_selection") != "selected"
                or not _only(found.get("repositories"), key.repo)
            ):
                raise DfxAppError("scope_mismatch", status)
            until = _expires(expires)
            now = self._clock()
            if until is None or until - RENEW_MARGIN_SECONDS <= now:
                raise DfxAppError("invalid_answer", status)
            if _kept(key):
                self._tokens[key] = _Token(token, until - RENEW_MARGIN_SECONDS)
            return token

    def _granted_now(self, installation_id: int) -> Mapping[str, str]:
        """The permissions the present verification of `installation_id` shows; called by `_token` under the lock. A
        token of another installation, also of a client made before, holds only while the verification of this very
        installation holds and is fresh (module docstring, "Further installations", "Head read installation"); of the
        provider's own one only while its verification is fresh, else it is verified again first (`_fresh`)."""
        if installation_id in self._further:
            return self._current_further(installation_id).permissions
        if installation_id == self._app.installation_id:
            return self._fresh().permissions
        head = self._current_head()
        if head.installation_id != installation_id:
            raise DfxAppError("head_read_mismatch")
        return head.permissions

    def installed_repositories(self) -> frozenset[str] | None:
        """The repositories the organization selected for its chosen installation, as GitHub reports them (`GET
        /installation/repositories`, `owner/name` in lower case, at most `github_access.MAX_INSTALLED`): the side of
        the merge writer's scope that this installation decides (ADR-1778 section 2), never a list of the hub. The token
        of this read may read metadata only: GitHub's answer must echo exactly `{"metadata": "read"}` and a valid
        `expires_at` more than `RENEW_MARGIN_SECONDS` away, as `_token` requires, else nothing is read with it (None).
        It is used for this read alone and is never kept or handed out. Only a repository of the installation's account
        counts. None when the provider is refused or not verified,
        or GitHub gives no complete answer (the scope keeps its last answer and asks again). Used by the hub's jobs
        only, never in a request (ADR-1191).
        With them, the repositories of the verified further installations (`reach`)."""
        found = self.reach_answer()
        return None if found is None else found.repos

    def reach(self) -> tuple[frozenset[str], bool] | None:
        """The names and the completeness of `reach_answer`, for a caller that takes no facts."""
        found = self.reach_answer()
        return None if found is None else (found.repos, found.partial)

    def reach_answer(self) -> Reached | None:
        """`installed_repositories`, whether it may lack the repositories of a further installation
        (`further_pending`) and of which accounts (`_in_doubt`), and GitHub's facts of exactly these repositories, all
        of one moment and in one value: a
        check that ends right after it never makes an answer without an installation look complete, and the provider
        keeps no facts of its own beside it. The facts of the provider's own installation are those of this very ask
        (`Listed`), those of a further installation the ones of its verification that is in force (`Further.repos`),
        so an ask or a check that ends late and is not accepted leaves no fact behind: whoever accepts this answer
        (`github_access.Scope`, by the number of its ask) takes the names and the facts together, and who drops it
        drops both. The facts name what GitHub said of a repository and decide nothing about access.
        The further repositories are those their last verification read; an answer after a start or a refusal asks for
        these first (`verify_further`) until each has a definite result, so it does not leave them out. A failure of
        theirs never takes away this answer (module docstring, "Further installations"). None also when the provider's
        own binding was refused meanwhile."""
        try:
            self._fresh()
            with self._lock:
                account = self._account
                if self._refusal is not None or account is None:
                    return None
            own = self._installed(self._app.installation_id, account.login)
        except DfxAppError:
            return None
        if own is None:
            return None
        if self.further_pending():
            with contextlib.suppress(DfxAppError):
                self.verify_further()
        with self._lock:
            if self._refusal is not None or self._verified is None:
                return None
            further = list(self._further.values())
            facts: dict[str, RepositoryFacts] = {}
            for found in further:
                facts.update(may_write(listed_facts(found.repos), found.permissions))
            facts.update(may_write(listed_facts(own), self._verified.permissions))
            repos = own.union(*(found.repos for found in further))
            lacking = self._in_doubt()
            return Reached(repos, bool(lacking), MappingProxyType(facts), lacking, self._sure_since(self._verified))

    def _sure_since(self, own: Verified) -> float:
        """Under the lock: when the oldest check in force that is not in doubt (`_in_doubt`) asked GitHub, of the own
        installation or a further one. What GitHub told of before it is in the answer, whatever asked for the answer."""
        checks = [found.at for at, found in self._further.items() if at not in (self._further_open or ())]
        return min([*checks, *([] if self._own_open else [own.at])], default=self._clock())

    def _in_doubt(self) -> frozenset[str]:
        """Under the lock: the accounts, in lower case, of whose repositories and rights the provider may hold an older
        word of GitHub: that of its own installation after a renewal without an answer (`_own_open`), and those of the
        further ones that are open (`further_pending`). The empty name stands for an account whose login is not known,
        as its installation was never verified or only a list nobody could read names it (`_further_unread`)."""
        found = {self._account.login.lower()} if self._own_open and self._account is not None else set[str]()
        if self.further_pending():
            kept = [self._further.get(installation_id) for installation_id in self._further_open or ()]
            found.update("" if item is None else item.account.login.lower() for item in kept)
            if self._further_open is None or self._further_unread:
                found.add("")
        return frozenset(found)

    def _open_named(self) -> None:
        """Under the lock: every further installation of the list in force is open until its next check, and whether
        there are others is not known until the list is read again (Review 2 of #5708)."""
        self._further_unread = True
        if self._further_open is not None:
            self._further_open |= frozenset(self._further_named)

    def _installed(self, installation_id: int, login: str) -> frozenset[str] | None:
        """What installation `installation_id` reaches of the repositories of account `login`, as GitHub reports it
        (`installed_repositories`), with the facts of the same answer (`Listed`); None for an answer that is not
        complete or a token that is not exactly the asked one. A failed request raises its `DfxAppError`. It keeps
        nothing on the provider: the caller that takes the names takes the facts with them."""
        began = datetime.fromtimestamp(self._clock(), UTC)  # of every fact of this ask (`RepositoryFacts.asked_at`)
        status, _headers, body = self._send(
            "POST",
            f"/app/installations/{installation_id}/access_tokens",
            f"Bearer {app_jwt(self._app, self._clock())}",
            json={"permissions": {"metadata": "read"}},
            app=True,
            installation=installation_id,
        )
        minted = _json(body) if status == 201 else None
        if not isinstance(minted, dict):
            return None
        token, until = minted.get("token"), _expires(minted.get("expires_at"))
        if (
            not isinstance(token, str)
            or _TOKEN_RE.fullmatch(token) is None
            # exactly the asked permissions and a valid expiry, as `_token` requires: a widened token is never used
            or minted.get("permissions") != {"metadata": "read"}
            or until is None
            or until - RENEW_MARGIN_SECONDS <= self._clock()  # the margin of `_token`, on every path alike
        ):
            return None
        owner = login.lower()
        facts: dict[str, RepositoryFacts] = {}
        for page in range(1, MAX_INSTALLED // 100 + 1):
            status, _headers, body = self._send(
                "GET",
                "/installation/repositories",
                f"token {token}",
                params={"per_page": 100, "page": page},
                installation=installation_id,
            )
            data = _json(body) if status == 200 else None
            repos = data.get("repositories") if isinstance(data, dict) else None
            if not isinstance(repos, list):
                return None
            for repo in repos:
                name = repo.get("full_name") if isinstance(repo, dict) else None
                if isinstance(name, str) and name.lower().partition("/")[0] == owner:
                    facts[name.lower()] = replace(_repository_facts(repo), asked_at=began)
            if len(repos) < 100:
                break
        del token
        return Listed(facts)

    # --- the App's own webhook (ADR-2032 S1) -----------------------------------------------------------------------

    def hook_page(self, cursor: str | None) -> tuple[int, bytes, str | None]:
        """One page of the list of deliveries of the App's own webhook, with the App's JWT, which needs no permission
        (`agent_hub.deliveryledger.listing`): GitHub's status, body and `Link` header. Under the provider's rate guard
        and bounds like every request of it, and its own hold (`_send` with `ledger`); a failed request raises its
        `DfxAppError`. Used by the job `deliveryledger.compare` only, never in a request (ADR-1191)."""
        params: dict[str, str | int] = {"per_page": ledger_listing.PER_PAGE}
        if cursor is not None:
            params["cursor"] = cursor
        status, headers, body = self._send(
            "GET",
            ledger_listing.DELIVERIES_PATH,
            f"Bearer {app_jwt(self._app, self._clock())}",
            params=params,
            app=True,
            ledger=True,
        )
        return status, body, headers.get("link")

    def hook_redeliver(self, attempt_id: int) -> ledger_listing.Answered:
        """GitHub's answer to the redelivery of the App webhook's attempt `attempt_id` (`POST
        /app/hook/deliveries/{id}/attempts`, ADR-2032 S1c) with the App's JWT, as `hook_page` sends: a rate limit
        answer, which `_send` raises after holding the ledger only, is GitHub's status with the time
        GitHub's answer names (`named_at`), None when it names none, so the ledger holds the hook by
        its own waits; every other failure raises its `DfxAppError`, also a provider refused or not yet verified
        before anything leaves (`_admit_verified`)."""
        try:
            status, headers, _body = self._send(
                "POST",
                ledger_listing.attempts_path(attempt_id),
                f"Bearer {app_jwt(self._app, self._clock())}",
                app=True,
                ledger=True,
                verified=True,
            )
        except DfxAppError as failed:
            if failed.code == "rate_limited" and failed.status is not None:
                return ledger_listing.Answered(failed.status, failed.named_at, True)
            raise
        return ledger_listing.answered(status, headers, self._clock())

    def hook_content(self, attempt_id: int) -> tuple[ledger_listing.Answered, bytes]:
        """GitHub's answer to the read of the App webhook's attempt `attempt_id` with its content and the body of that
        answer (`GET /app/hook/deliveries/{id}`, ADR-2032, amendment of 2026-12-31) with the App's JWT, sent and
        refused as `hook_redeliver`."""
        try:
            status, headers, body = self._send(
                "GET",
                ledger_listing.delivery_path(attempt_id),
                f"Bearer {app_jwt(self._app, self._clock())}",
                app=True,
                ledger=True,
                verified=True,
            )
        except DfxAppError as failed:
            if failed.code == "rate_limited" and failed.status is not None:
                return ledger_listing.Answered(failed.status, failed.named_at, True), b""
            raise
        return ledger_listing.answered(status, headers, self._clock()), body

    def hook_address(self) -> str | None:
        """The URL the App's own webhook posts to (`GET /app/hook/config`, ADR-2032 S1c) with the App's JWT, as
        `hook_page` sends; None when GitHub's answer names none. A failed request raises its `DfxAppError`, also a
        provider refused or not yet verified before anything leaves (`_admit_verified`)."""
        status, _headers, body = self._send(
            "GET",
            ledger_listing.CONFIG_PATH,
            f"Bearer {app_jwt(self._app, self._clock())}",
            app=True,
            ledger=True,
            verified=True,
        )
        found = _json(body)
        if status != 200 or not isinstance(found, dict):
            raise DfxAppError("unavailable" if status >= 500 else "invalid_answer", status)
        url = found.get("url")
        return url if isinstance(url, str) else None

    def hook_budget(self, now: float) -> int | None:
        """The points of the App's own JWT limit the ledger's last answer left at `now` (`listing.Source.budget`): 0
        while the guard or the ledger's own hold holds, None without a reading of the current window. Only the ledger's
        own answers make the reading (`_send` with `ledger`); the guard's, fed by every other answer of the provider,
        is never it."""
        if not self.guard.admits(now) or self._ledger_hold > now:
            return 0
        reading = self._ledger_reading
        if reading is None or now >= reading[1]:
            return None
        return reading[0]

    # --- the further installations ---------------------------------------------------------------------------------

    def further_on(self, owner: str) -> Further | None:
        """The verified further installation on the GitHub account `owner` (its login, any case), from memory: one read
        of one reference without the provider's lock, which `verify` and `_token` hold during their requests to GitHub
        (as `ready`). The pull reader asks here inside its transaction (`ReaderApp.guard_on`), so its row locks never
        wait for GitHub."""
        wanted = owner.lower()
        return next((found for found in self._further.values() if found.account.login.lower() == wanted), None)

    def granted_at(self, permission: str, level: str) -> dict[str, float]:
        """Per account (its login in lower case) whose kept verification grants `permission` at `level`, the time of
        that verification (`Verified.at`, `Further.at`), for the provider's own installation (`verify`) and the further
        ones (`verify_further`), from memory, without the provider's lock and without a call to GitHub (KONZEPT E-93):
        the job `dfx_app.verify` decides again every refusal for its lack that ended before it (`automerge.granted`)."""
        account, verified = self._account, self._verified
        found = {
            item.account.login.lower(): item.at
            for item in self._further.values()
            if item.permissions.get(permission) == level
        }
        if account is not None and verified is not None:
            if verified.permissions.get(permission) == level:
                found[account.login.lower()] = verified.at
            else:
                found.pop(account.login.lower(), None)
        return found

    def further_pending(self) -> bool:
        """Whether a further installation the organization named, or some of its repositories, may be missing from
        `installed_repositories`: its last check has no definite answer (`TRANSIENT`), two checks at once left it open
        (`_take_further`), or the list that may name it could not be read (`_further_unread`), from memory."""
        still = self._further_open  # read once: another thread may replace it meanwhile
        return self._further_binding is not None and (still is None or bool(still) or self._further_unread)

    def _current_further(self, installation_id: int) -> Further:
        """The verified further installation, while its verification is at most `VERIFY_SECONDS` old; an older one is
        `unavailable`, as GitHub did not confirm it since."""
        with self._lock:
            found = self._further.get(installation_id)
            if found is None:
                raise DfxAppError("repo_outside_account")
            if self._clock() - found.at > VERIFY_SECONDS:
                raise DfxAppError("unavailable", message="further_stale")
            return found

    def _end_further(self, installation_id: int) -> None:
        """End one further installation and drop its tokens; every other installation stays as it is."""
        with self._lock:
            self._further = {kept: found for kept, found in self._further.items() if kept != installation_id}
            for key in [key for key in self._tokens if key.installation_id == installation_id]:
                del self._tokens[key]

    def _name_further(self, listed: Callable[[str, int], tuple[Binding, ...]]) -> tuple[Mapping[int, int], int]:
        """Read the organization's list, put it in force and end what it no longer names (`verify_further`): the list
        and the count of refusals (`_refusals`) at that moment."""
        with self._further_naming:
            try:
                chosen = listed(self.tenant, self.identity.app_id)
            except Exception:  # nothing of a failed read is named, and no installation is checked
                with self._lock:
                    self._open_named()
                raise DfxAppError("binding_unavailable") from None
            ambiguous = any(item.ambiguous for item in chosen)
            wanted = {
                item.installation_id: item.account_id
                for item in chosen
                if not ambiguous and item.installation_id is not None and item.account_id is not None
            }
            with self._lock:
                refusals = self._refusals
                # one named before keeps its result, a new name or account has none yet
                before, still = self._further_named, self._further_open
                self._further_unread = False
                self._further_open = frozenset(
                    named
                    for named, account_id in wanted.items()
                    if still is None or named in still or before.get(named) != account_id
                )
                self._further_named = wanted
                for named, account_id in before.items():
                    if wanted.get(named) != account_id:
                        # also one no check verified yet: an answer asked for before its name went comes too late, also
                        # when the organization names it again
                        self._further_decided[named] = self._further_asks.get(named, 0) + 1
                for kept in list(self._further.values()):
                    if wanted.get(kept.installation_id) != kept.account.id:
                        self._end_further(kept.installation_id)
        if ambiguous:
            raise DfxAppError("further_ambiguous")
        return wanted, refusals

    def _take_further(self, installation_id: int, account_id: int, ask: int, result: Further | str) -> Further | str:
        """Take the result of the check number `ask` of one further installation (`verify_further`), under the lock, and
        answer it as it counts:

        - for an installation or account the list in force no longer names, nothing is taken (`further_ended`);
        - a definite result that a later check's contradicts, or asked for before the organization took the name off and
          back on, comes too late (`further_overtaken`), be it good or a refusal; a good one contradicts also when it
          read a wider grant or another list of repositories than the kept verification holds (`_agrees`, Review 2 of
          #4443). What GitHub says now is not known, so the installation is open and asked again soon;
        - an earlier refusal counts while a later check still asks, and the installation stays open until that ends.

        The one rule where a check is taken (Review 2 of #4420, Review 1 of #4443): a definite result counts unless a
        newer definite one was taken; a refusal counts as it is, and a good result only cut down to every answer that
        a newer check showed (`_ceiling`) and to every answer of any check that arrived after this check was sent, also
        before its own withdrawal step (`_late_ceiling`); it is not taken at all when a definite refusal of any check
        arrived after it was sent (`_refusal_arrived`). So it is never wider than a newer read or an answer that came
        while it ran allowed, also when that check's listing failed (`TRANSIENT`); with it, its time renews the kept
        verification. Whether it was cut is judged against the result as it was read, across all ceilings together
        (Review 2 of #4443). A narrowing counts at once and is never held back (`_withdraw_further`).

        Every kind of answer of another check against its arrival, for a good result of this check (Review 1 of #4443):

        ===================== ========================== ============================ ==============================
        answer of the other   arrived before this check  arrived while it ran         arrived after its take
        check                 was sent
        ===================== ========================== ============================ ==============================
        good, or showing a    nothing: this check read   cuts this result down to it  narrows the kept verification
        withdrawal (at its    later                      (`_late_ceiling`); a cut     at once and drops the tokens
        withdrawal step)                                 leaves it open               beyond (`_withdraw_further`)
        failed (`TRANSIENT`)  nothing: no word of GitHub nothing                      nothing
        definite refusal      nothing: this check read   this result is not taken     taken when its check is newer
                              later                      (`further_overtaken`), open  (ends it), else open; the kept
                                                                                      tokens are dropped either way
        ===================== ========================== ============================ ==============================

        A refusal of this check counts unless a newer definite result was taken, and drops the kept tokens either way.
        An answer that arrives after a take never widens anything: a good one counts only by its own take, and where
        that check is older than the one taken and read a wider grant or another list, it leaves the installation open
        (`_agrees`, Review 2 of #4443).

        It fails closed: the order in which GitHub's answers arrive is not the order in which GitHub read, so an answer
        that came while this check ran may be the older one, read before a grant. A result such an answer cut or kept
        out leaves the installation open (`further_pending`), so the merge scope's next `reach` and at the latest the
        job's next pass (`dfx_app.verify`, 300 s) ask again; a check that nothing overlaps is taken whole. Meanwhile the
        writer's token is refused for the permission cut (`permission_missing`): a merge that lacks `contents: write` is
        put back `unwritten` and looked at again after 60 s (`merging.executor`); a head that changes a workflow file
        and lacks `workflows: write` ends `workflows_permission_missing`. The job's first pass whose verification shows
        the grant decides an auto-merge refused so again (`automerge.granted`); a merge a person ordered (origin `api`)
        stays refused, and the person can order it again."""
        # `sent` is always kept for a check that gets past `_further_decided` below: `_ask_further` keeps it before the
        # check asks, `_forget_late` drops only checks older than `_further_decided`, which never falls, and only this
        # take pops it, once per check; the default 0, sent before every arrival, is never used (Review 2 of #4443)
        sent = self._arrivals.sent.get(installation_id, {}).pop(ask, 0)
        if self._further_named.get(installation_id) != account_id:
            return "further_ended" if isinstance(result, Further) else result
        this, still = frozenset({installation_id}), self._further_open or frozenset()
        kept = self._further.get(installation_id)
        if not isinstance(result, Further) and result in TRANSIENT:
            # also with a kept verification: its list may lack a repository made since (Review 2 of #5708)
            self._further_open = still | this
            return result
        if not isinstance(result, Further):
            self._refusal_arrived(installation_id)
        if ask < self._further_decided.get(installation_id, 0):
            return self._not_taken(installation_id, result, agrees=_agrees(kept, result))
        if isinstance(result, Further) and self._arrivals.refused.get(installation_id, 0) > sent:
            return self._not_taken(installation_id, result, agrees=False)
        ceilings = (self._ceiling(installation_id, ask), self._late_ceiling(installation_id, sent))
        cut = False
        if isinstance(result, Further):
            # whether any later answer cut the good result is judged against the result as it was read, across all
            # ceilings together: a first ceiling that already narrowed it hides no cut of the next (Review 2 of #4443)
            read = dict(result.permissions)
            narrowed = read
            for ceiling in ceilings:
                if ceiling is not None:
                    narrowed = _smaller(narrowed, ceiling)
            cut = narrowed != read
            result = replace(result, permissions=narrowed)
        self._further_decided[installation_id] = ask
        self._forget_late(installation_id)
        if isinstance(result, Further):
            self._further = {**self._further, installation_id: result}
            self._further_open = still | this if cut else still - this
            self._drop_withdrawn(installation_id, result.permissions)
        else:
            self._end_further(installation_id)
            self._further_open = still - this if ask == self._further_asks[installation_id] else still | this
        return result

    def _ceiling(self, installation_id: int, ask: int) -> dict[str, str] | None:
        """Under the lock: the smallest of the permissions GitHub's answers to checks newer than `ask` showed
        (`_further_reads`), None without such an answer; the answers of checks not newer than the last definite result
        taken are forgotten first, as no result can need them any more."""
        decided = self._further_decided.get(installation_id, 0)
        kept = self._further_reads.get(installation_id, {})
        reads = {number: read for number, read in kept.items() if number > decided}
        self._further_reads[installation_id] = reads
        newer = [number for number in reads if number > ask]
        return dict(reads[min(newer)]) if newer else None

    def _late_ceiling(self, installation_id: int, sent: int) -> dict[str, str] | None:
        """Under the lock: the smallest of the permissions shown by GitHub's answers, of any check, that arrived after
        the arrival number `sent` (`_Arrivals.late`), None without such an answer."""
        late = self._arrivals.late.get(installation_id, {})
        later = [number for number in late if number > sent]
        return dict(late[min(later)]) if later else None

    def _forget_late(self, installation_id: int) -> None:
        """Under the lock: forget the checks older than the last definite result taken, which are never taken, and the
        answers that arrived before every check still waiting for its take was sent; with none waiting, all of them, as
        a check sent later never needs them."""
        decided = self._further_decided.get(installation_id, 0)
        sent = self._arrivals.sent.get(installation_id, {})
        waiting = {ask: number for ask, number in sent.items() if ask >= decided}
        self._arrivals.sent[installation_id] = waiting
        bound = min(waiting.values(), default=self._arrivals.count)
        self._arrivals.late[installation_id] = _ceilings(self._arrivals.late.get(installation_id, {}), bound)

    def _refusal_arrived(self, installation_id: int) -> None:
        """Under the lock: a definite refusal of GitHub for one further installation arrived (`_take_further`), be it
        taken or not: it gets the next arrival number, so no good result of a check sent before it is taken
        (`_Arrivals.refused`), and every kept token of the installation is dropped, so every write until the next check
        mints its token with GitHub's word (Review 1 of #4443)."""
        self._arrivals.count += 1
        self._arrivals.refused[installation_id] = self._arrivals.count
        self._drop_withdrawn(installation_id, {})

    def _ask_further(self, installation_id: int) -> int:
        """Under the lock: the number of a new check of one further installation, given before it asks GitHub, with the
        number of the last arrival at that moment (`_Arrivals.sent`): every answer that arrives after it cuts its good
        result (`_take_further`, Review 1 of #4443)."""
        ask = self._further_asks[installation_id] = self._further_asks.get(installation_id, 0) + 1
        self._arrivals.sent.setdefault(installation_id, {})[ask] = self._arrivals.count
        return ask

    def _not_taken(self, installation_id: int, result: Further | str, *, agrees: bool) -> Further | str:
        """Under the lock: the answer to a result `_take_further` does not take. One that `agrees` with what is kept is
        answered as it is; any other leaves the installation open, to be asked again soon (`further_overtaken`)."""
        if agrees:
            return result
        self._further_open = (self._further_open or frozenset()) | frozenset({installation_id})
        return "further_overtaken"

    def verify_further(self) -> dict[int, Further | str]:
        """Verify the further installations the organization named (module docstring, "Further installations"), each on
        its own, outside the provider's lock while GitHub is asked: by its ID the verification that passed or the code
        of its failure. `further_ambiguous` ends all of them; a list that could not be read (`binding_unavailable`)
        changes nothing. Two checks may run at once (the job and a scope): an earlier one that ends late neither brings
        back what the later one ended nor ends what it confirmed (`_take_further`). A refusal of the provider's own
        binding meanwhile ends the check with it. Used by the hub's jobs only, never in a request (ADR-1191)."""
        if self._further_binding is None:
            return {}
        wanted, refusals = self._name_further(self._further_binding)
        outcome: dict[int, Further | str] = {}
        for installation_id, account_id in wanted.items():
            with self._lock:
                self._unrefused(refusals)  # also when none of them is asked for any more
                if self._further_named.get(installation_id) != account_id:
                    # taken off the list while an installation before it was asked for: GitHub is not asked under a
                    # name that no longer holds, so its answer never counts once the name is back
                    outcome[installation_id] = "further_ended"
                    continue
                ask = self._ask_further(installation_id)
            result: Further | str
            try:
                account, granted, asked = self._named("further", installation_id, account_id)
                # a withdrawal GitHub just showed counts before the listing, which may fail after it (`TRANSIENT`)
                self._withdraw_further(installation_id, account_id, ask, granted)
                repos = self._installed(installation_id, account.login)
                if repos is None:
                    raise DfxAppError("invalid_answer")
                result = Further(installation_id, account, granted, repos, asked)  # the time of the permissions' read
            except DfxAppError as error:
                result = error.code
            with self._lock:  # no `_refuse` falls between the check and the store (as `verify_head_read`)
                self._unrefused(refusals)
                outcome[installation_id] = self._take_further(installation_id, account_id, ask, result)
        return outcome

    def _withdraw_further(self, installation_id: int, account_id: int, ask: int, granted: Mapping[str, str]) -> None:
        """Take a withdrawal that GitHub's answer to the check number `ask` of a verified further installation shows
        (`granted`), before its repositories are listed (Review 2 of #4357, finding 4): its kept verification keeps each
        permission only at the smaller of its level and the shown one, with its time, and every kept token of it beyond
        `granted` is dropped, so a listing that fails after it (`TRANSIENT`, which keeps the last verification) never
        brings the larger grant back. It only ever narrows: a wider grant counts only with a check that passed in full
        (`_take_further`), and an installation of another account or none verified is left alone.

        It fails closed (Review 2 of #4390, Review 1 of #4420): the number `ask` never holds a narrowing back, so an
        older check's answer narrows also a newer grant a check confirmed in full, until the next check; that is the
        safe direction. It also keeps the answer as the ceiling of every older check's good result (`_further_reads`,
        `_ceiling`), so such a result that ends later is taken without what this answer withdrew (Review 2 of #4420);
        a refusal still counts as it would without it. The step gets the next number in the order of arrival, and the
        answer is also the ceiling of the good result of every check sent before it arrived, whatever its number
        (`_Arrivals.late`, `_late_ceiling`, Review 1 of #4443)."""
        with self._lock:
            reads = {**self._further_reads.get(installation_id, {}), ask: dict(granted)}
            self._further_reads[installation_id] = _ceilings(reads, self._further_decided.get(installation_id, 0))
            self._arrivals.count += 1
            late = {**self._arrivals.late.get(installation_id, {}), self._arrivals.count: dict(granted)}
            self._arrivals.late[installation_id] = late
            self._forget_late(installation_id)
            kept = self._further.get(installation_id)
            if kept is None or kept.account.id != account_id:
                return
            smaller = _smaller(kept.permissions, granted)
            if smaller != dict(kept.permissions):
                self._further = {**self._further, installation_id: replace(kept, permissions=smaller)}
            self._drop_withdrawn(installation_id, granted)

    def _unrefused(self, refusals: int) -> None:
        """Under the lock: raises when the provider's own binding was refused since its count of refusals was
        `refusals`, or is not verified (`verify_further`)."""
        if self._refusals != refusals or self._refusal is not None or self._verified is None:
            raise DfxAppError(self._refusal or "unverified")

    # --- the head read installation --------------------------------------------------------------------------------

    def _refuse_head(self, code: str, status: int | None = None) -> DfxAppError:
        """End the head read installation's verification and drop its kept tokens; the provider's own installation
        and its tokens stay as they are."""
        with self._lock:
            head = self._head
            self._head, self._head_refusal = None, code
            if head is not None:
                for key in [key for key in self._tokens if key.installation_id == head.installation_id]:
                    del self._tokens[key]
        return DfxAppError(code, status)

    def _current_head(self) -> HeadRead:
        """The verified head read installation, while its verification is at most `VERIFY_SECONDS` old; else the
        refusal (`head_read_unverified` before any verification, `head_read_stale` after)."""
        with self._lock:
            head = self._head
            if head is None:
                raise DfxAppError(self._head_refusal or "head_read_unverified")
            if self._clock() - head.at > VERIFY_SECONDS:
                raise DfxAppError("head_read_stale")
            return head

    def verify_head_read(self) -> HeadRead | None:
        """Verify the head read installation the organization authorized (module docstring, "Head read
        installation"), in the job `dfx_app.verify` only: None when it authorized none (then nothing is kept), the
        verification when it passed; any refusal ends the head read installation, never the provider's own one."""
        if self._head_binding is None:
            raise self._refuse_head("head_read_not_configured")
        identity = self.identity
        try:
            bound = self._head_binding(self.tenant, identity.app_id)
        except Exception:  # a failed read of the authorization is no authorization; nothing of it is named
            raise self._refuse_head("binding_unavailable") from None
        if bound is None:
            self._refuse_head("head_read_unbound")
            return None
        if bound.ambiguous or bound.installation_id is None or bound.account_id is None:
            raise self._refuse_head("head_read_ambiguous")
        with self._lock:
            refusals = self._refusals
        try:
            head = self._head_checked(bound.installation_id, bound.account_id)
        except DfxAppError as error:
            raise self._refuse_head(error.code, error.status) from None
        with self._lock:  # the check and the store under one hold: no `_refuse` can fall between them
            if self._refusals != refusals or self._refusal is not None or self._verified is None:
                # the provider's own binding was refused while GitHub was asked (`_refuse` in another job thread),
                # also when it verified again since: the result of that check is dropped and stays refused until the
                # next verification of the head read installation itself
                raise self._refuse_head(self._refusal or "unverified")
            kept = self._head
            if kept is not None and kept.installation_id != head.installation_id:
                for key in [key for key in self._tokens if key.installation_id == kept.installation_id]:
                    del self._tokens[key]
            self._head, self._head_refusal = head, None
            self._drop_withdrawn(head.installation_id, head.permissions)
        return head

    def _head_checked(self, installation_id: int, account_id: int) -> HeadRead:
        """The checks of `verify_head_read` at GitHub (module docstring, "Head read installation"); any failure is the
        `DfxAppError` of its code, which the caller turns into the refusal of the head read installation."""
        other, granted, asked = self._named("head_read", installation_id, account_id)
        operation = self.identity.operations.get(HEAD_OPERATION)
        if operation is None:
            raise DfxAppError("unknown_operation")
        if any(LEVELS.get(granted.get(name, ""), 0) < LEVELS[level] for name, level in operation.permissions.items()):
            raise DfxAppError("permission_missing", 200)
        repos = self._installed(installation_id, other.login)
        if repos is None:
            raise DfxAppError("invalid_answer")
        return HeadRead(installation_id, other, granted, repos, asked)

    def _named(self, use: str, installation_id: int, account_id: int) -> tuple[Account, dict[str, str], float]:
        """The account and the permissions of another installation of the App than the provider's own, as GitHub names
        them: of this App, on exactly the account `account_id` of type Organization, not suspended; any failure is the
        `DfxAppError` of its code, a refusal named after its `use` (`head_read`, `further`). The third value is the
        verification's time (`HeadRead.at`, `Further.at`): taken right before GitHub is asked for the permissions, so a
        refusal GitHub gave after a revocation during the rest of the check (the listing) never looks older than it."""
        identity = self.identity
        self._fresh()  # the organization's binding of the App and its own installation hold first
        with self._lock:
            account = self._account
        if account is None:
            raise DfxAppError("unverified")
        if installation_id == self._app.installation_id or account_id == account.id:
            # never a second way to the provider's own installation or account: they stay bound as they are
            raise DfxAppError(f"{use}_same_as_primary")
        asked = self._clock()
        status, found = self._app_get(f"/app/installations/{installation_id}", installation_id)
        if status == 404:
            raise DfxAppError(f"{use}_installation_missing", status)
        if status != 200 or not isinstance(found, dict):
            raise DfxAppError("unavailable" if status >= 500 else "invalid_answer", status)
        other = _account(found.get("account"))
        permissions = found.get("permissions")
        if (
            found.get("id") != installation_id
            or found.get("app_id") != identity.app_id
            or other is None
            or other.id != account_id
            or found.get("target_type") != "Organization"
            or not isinstance(permissions, dict)
        ):
            raise DfxAppError(f"{use}_mismatch", status)
        if found.get("suspended_at") is not None:
            raise DfxAppError(f"{use}_suspended", status)
        return other, {str(k): str(v) for k, v in permissions.items()}, asked

    def head_read_installation(self) -> tuple[int, int] | None:
        """The verified head read installation and the ID of its account, from memory; None without a fresh one. A
        caller compares it with the organization's current authorization at use (`centralbuilds.jobs`)."""
        try:
            head = self._current_head()
        except DfxAppError:
            return None
        return head.installation_id, head.account.id

    def head_read_covers(self, repo: str) -> bool:
        """Whether `repo` (`owner/name`, any case) is one the verified head read installation reaches, from memory."""
        try:
            head = self._current_head()
        except DfxAppError:
            return False
        return repo.lower() in head.repos

    def head_client(self, repo: str, *, tenant: str) -> ScopedClient:
        """A client of the one operation `heads.read` on `repo` through the head read installation (module docstring),
        for the provider's own organization only (`cross_tenant`), while the organization's binding of the App holds,
        and only for a repository of that installation's account (`repo_outside_account`) that GitHub reports it
        reaches (`repo_outside_scope`)."""
        if tenant != self.tenant:
            raise DfxAppError("cross_tenant")
        self._fresh()
        operation = self.identity.operations.get(HEAD_OPERATION)
        if operation is None:
            raise DfxAppError("unknown_operation")
        head = self._current_head()
        owner, name = _repo_parts(repo)
        if owner.lower() != head.account.login.lower():
            raise DfxAppError("repo_outside_account")
        canonical = f"{head.account.login}/{name.lower()}"
        if canonical.lower() not in head.repos:
            raise DfxAppError("repo_outside_scope")
        for permission, level in operation.permissions.items():
            if LEVELS.get(head.permissions.get(permission, ""), 0) < LEVELS[level]:
                raise DfxAppError("permission_missing", message=permission)
        key = TokenKey(
            self._app.app_id,
            operation.role,
            head.installation_id,
            tenant,
            canonical.lower(),
            tuple(sorted(operation.permissions.items())),
        )
        self._token(key)
        return ScopedClient(self, operation, canonical, key, None)

    def _drop(self, key: TokenKey) -> None:
        with self._lock:
            self._tokens.pop(key, None)

    def _drop_withdrawn(self, installation_id: int, granted: Mapping[str, str]) -> int:
        """Under the lock: drop every kept token of `installation_id` whose permissions the verification that passed
        just now (`granted`) no longer grants at their level, and answer how many (module docstring, "Withdrawn
        permissions"). The other installations' tokens and those it still grants stay. A mint keeps its token in the
        same hold of the lock as its request, and this runs in the hold that takes the verification, so a token
        GitHub gave before the withdrawal and kept after this drop cannot exist."""
        with self._lock:
            dropped = [
                key
                for key in self._tokens
                if key.installation_id == installation_id and _missing(granted, key.permissions) is not None
            ]
            for key in dropped:
                del self._tokens[key]
        if dropped:
            LOG.info("dfx_app.tokens_dropped installation_id=%d count=%d", installation_id, len(dropped))
        return len(dropped)

    def drop_if(self, key: TokenKey, token: str) -> None:
        """Forget the token of `key` GitHub refused (`401`), only while it is still the kept one."""
        with self._lock:
            kept = self._tokens.get(key)
            if kept is not None and kept.value == token:
                del self._tokens[key]


def _kept(key: TokenKey) -> bool:
    """Whether the token of `key` may be kept: not when its permissions name `UNKEPT`."""
    return UNKEPT not in key.permissions


def _smaller(kept: Mapping[str, str], granted: Mapping[str, str]) -> dict[str, str]:
    """Each permission of `kept` (a verification's) at the smaller of its level and the one `granted` shows, without one
    `granted` no longer shows at any level (`_withdraw_further`)."""
    smaller: dict[str, str] = {}
    for permission, level in kept.items():
        shown = granted.get(permission, "")
        if shown == level or LEVELS.get(shown, 0) >= LEVELS.get(level, len(LEVELS) + 1):
            smaller[permission] = level
        elif LEVELS.get(shown, 0) > 0:
            smaller[permission] = shown
    return smaller


def _agrees(kept: Further | None, result: Further | str) -> bool:
    """Whether the definite `result` of a check older than the last one taken agrees with the kept verification
    (`_take_further`): a refusal when none is kept; a good result when one is kept that lists the same repositories and
    grants each permission at least at the level the result read (Review 2 of #4443: a wider grant or another list it
    read is kept out, so it is asked again soon)."""
    if not isinstance(result, Further):
        return kept is None
    return (
        kept is not None
        and result.repos == kept.repos
        and _smaller(result.permissions, kept.permissions) == dict(result.permissions)
    )


def _ceilings(reads: Mapping[int, Mapping[str, str]], decided: int) -> dict[int, dict[str, str]]:
    """GitHub's answers by the number of their check (`_withdraw_further`) as ceilings: each the smallest of its own and
    every newer answer, so the ceiling of a result is the one of the oldest kept number above its own (`_ceiling`);
    the same for the numbers of their arrival (`_late_ceiling`), with `decided` the bound of `_forget_late`.
    Answers not newer than `decided` are left out, and an older ceiling equal to the next newer one too, as it changes
    no result; the ceilings left grow strictly smaller with age, so they are at most as many as the levels of all
    permissions together, however many checks fail."""
    ceilings: dict[int, dict[str, str]] = {}
    ceiling: dict[str, str] | None = None
    for number in sorted((number for number in reads if number > decided), reverse=True):
        smaller = dict(reads[number]) if ceiling is None else _smaller(reads[number], ceiling)
        if smaller != ceiling:
            ceilings[number] = smaller
        ceiling = smaller
    return ceilings


def _missing(granted: Mapping[str, str], permissions: tuple[tuple[str, str], ...]) -> str | None:
    """The first of `permissions` that `granted` (a verification's permissions) does not grant at its level, None when
    it grants them all (module docstring, "Withdrawn permissions")."""
    for permission, level in permissions:
        if LEVELS.get(granted.get(permission, ""), 0) < LEVELS.get(level, len(LEVELS) + 1):
            return permission
    return None


def _only(repositories: object, repo: str) -> bool:
    """Whether a minted token's `repositories` name exactly the one repository asked for."""
    return (
        isinstance(repositories, list)
        and len(repositories) == 1
        and isinstance(repositories[0], dict)
        and str(repositories[0].get("full_name", "")).lower() == repo.lower()
    )


def _expires(value: object) -> float | None:
    from agent_hub.pulls.github_app import _instant  # noqa: PLC0415 - the reader's parser of GitHub's times

    return _instant(value)


class RoleView:
    """The operations of one role (`DfxAppProvider.role`)."""

    def __init__(self, provider: DfxAppProvider, role: str) -> None:
        self._provider = provider
        self.role = role

    def __repr__(self) -> str:
        return f"RoleView(role={self.role!r})"

    def client(
        self, operation: str, repo: str, *, tenant: str, authorization: Authorization | None = None
    ) -> ScopedClient:
        """A client of `operation` for `repo` (module docstring, "Scope"); the token is minted or taken here."""
        return self._provider._client(self.role, operation, repo, tenant=tenant, authorization=authorization)


class ScopedClient:
    """The requests of one operation on one repository (module docstring). It holds the key of its token, never the
    token. The key alone says which repository that is, for every path and every renewal of the token; `repo` only names
    it for a reader, and changing it reaches no other one. The operation is the one the client and its key were made
    for: it picks the write rules of every request, so `operation` only reads it and takes no other one afterwards."""

    def __init__(
        self,
        provider: DfxAppProvider,
        operation: Operation,
        repo: str,
        key: TokenKey,
        authorization: Authorization | None,
    ) -> None:
        self._provider = provider
        self._operation = operation
        self.repo = repo
        self._key = key
        self._authorization = authorization
        self._results = results.Seen(repo)

    @property
    def operation(self) -> Operation:
        """The operation this client was made for. It has no setter: an assignment is refused (`AttributeError`), so
        no caller picks the write rules of another operation for a client it holds."""
        return self._operation

    def __repr__(self) -> str:
        return f"ScopedClient(operation={self.operation.name!r}, repo={self.repo!r})"

    def record(self, commit: str, keep: Callable[[str], None]) -> None:
        """Let the hub keep the commit of a refresh only when this client of `measuring.results` made it of the two
        lists and GitHub verified it, so the record `recover` trusts never holds another one: `keep` gets the very
        commit that was checked."""
        if self.operation.name != "measuring.results" or not self._results.made(commit):
            raise DfxAppError("commit_unverified")
        keep(commit)

    def recover(self, commit: str, number: int) -> None:
        """Finish the refresh an earlier client of `measuring.results` began: only with the commit and the pull request
        the hub's own record names as pending for the organization and the repository of this client's token
        (`pending`). The caller's word is never enough, and without a record to ask nothing is pending. It authorizes
        the two writes of that refresh once (`results.Recovery`). Refused or not, it ends an earlier authorization and
        every write this client could send for what it read or made before (`results.Seen.begins`)."""
        self._results.begins()
        recovery = results.Recovery(commit, number)
        self._check_pending(recovery)
        self._results.recovers(recovery)

    def _check_pending(self, recovery: results.Recovery) -> None:
        """Refuse a recovery the hub's record does not name as pending right now. The record is asked for the repository
        of the token's key, which nothing changes after the client was made, and a client that names another one by now
        is refused, so the record, both writes and the token are of one repository."""
        pending, key = self._provider._pending, self._key
        if (
            self.operation.name != "measuring.results"
            or pending is None
            or self.repo.lower() != key.repo
            or not pending(key.tenant, key.repo, recovery.commit, recovery.number)
        ):
            raise DfxAppError("recovery_refused")

    def _rest_path(self, path: str) -> str:
        if (
            not path.startswith("/")
            or any(mark in path for mark in ("?", "#", "//", "%", "\\"))
            or any(segment in (".", "..") for segment in path.split("/"))
        ):
            # a segment `.` or `..` is refused; `base...head` of a comparison is a name, not a step
            raise DfxAppError("path_refused")
        prefix = f"/repos/{self._key.repo}"
        lowered = path.lower()
        if lowered == prefix:
            return ""
        if lowered.startswith(prefix + "/"):
            return path[len(prefix) + 1 :]
        raise DfxAppError("cross_repo" if lowered.startswith("/repos/") else "path_refused")

    def _check_write(self, method: str, rest: str, body: Any) -> None:
        name = self.operation.name
        for allowed, pattern in WRITES.get(name, ()):
            match = pattern.fullmatch(rest)
            if method == allowed and match is not None:
                break
        else:
            raise DfxAppError("path_refused")
        if name in TEXT_ONLY and (
            not isinstance(body, dict) or set(body) != {"body"} or not isinstance(body["body"], str)
        ):
            raise DfxAppError("body_refused")
        if self.operation.protected:
            authorization = self._authorization
            if (
                authorization is None
                or int(match.group(1)) != authorization.number
                or not isinstance(body, dict)
                or body.get("sha") != authorization.head_sha
            ):
                raise DfxAppError("authorization_mismatch")
        if name == "status.release" and not _release_status(body):
            raise DfxAppError("body_refused")
        if name == "pull.release" and not release_pull.allowed(body):
            raise DfxAppError("body_refused")
        if name == "pull.base" and not base_take.allowed(body):
            raise DfxAppError("body_refused")
        if name == "measuring.results" and not self._results.allowed(method, rest, body):
            raise DfxAppError("body_refused")
        self._check_named(method, body)

    def _check_named(self, method: str, body: Any) -> None:
        """What the hub shows on a commit carries no name of a verdict, and what its CI controller reports no name of
        another one."""
        name = self.operation.name
        rule = {"run.display": display.refusal, "ci.checks": ci_checks.refusal}.get(name)
        if rule is not None:
            refused = rule(method, body, self._provider.approval_names)
            if refused is not None:
                raise DfxAppError(refused)
        if name == "status.hub" and isinstance(body, dict):
            context = str(body.get("context", "")).strip().lower()
            if context in self._provider.approval_names:
                raise DfxAppError("approval_forgery")
            if context in _RELEASE_NAMES:
                raise DfxAppError("release_forgery")

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Mapping[str, str | int] | None = None,
        etag: str | None = None,
        check: Callable[[], None] | None = None,
    ) -> Answer:
        """One REST request below the client's repository (module docstring); `etag` makes a `GET` conditional
        (`If-None-Match`; GitHub's `304` counts against no budget). `check` runs once the token is there, right before
        the send: what it raises leaves this request unsent. A write of `CHECKED` is refused without one."""
        method = method.upper()
        if self.operation.name in CHECKED and method != "GET" and check is None:
            raise DfxAppError("authorization_missing")
        # any write ends the authorization to finish a refresh, whatever becomes of it (`results.Recovery`)
        recovery = None if method == "GET" else self._results.taken()
        if method not in METHODS:
            raise DfxAppError("path_refused")
        rest = self._rest_path(path)
        if recovery is not None:
            if not recovery.fits(method, rest, json):
                raise DfxAppError("body_refused")
        elif method != "GET":
            self._check_write(method, rest, json)
        answer = self._sent(
            method,
            path,
            json=json,
            params=params,
            etag=etag if method == "GET" else None,
            recovery=recovery,
            check=check,
        )
        if self.operation.name == "measuring.results":
            self._results.took(method, rest, answer.status, answer.data)
        if recovery is not None:
            self._results.recovers(recovery.after(answer.status, answer.data))
        return answer

    def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> Answer:
        """One GraphQL request, only for an operation that allows it, and a mutation only from `MUTATIONS` of its
        operation; a protected operation's queue mutations only for the authorized pull request (`id` its node ID) and
        the enqueue only with `head` the authorized head."""
        if not self.operation.graphql:
            raise DfxAppError("graphql_refused")
        found = dict(variables or {})
        if _MUTATION_RE.search(query) is not None:
            folded = _folded(query)
            if folded not in MUTATIONS.get(self.operation.name, frozenset()):
                raise DfxAppError("graphql_refused")
            authorization = self._authorization
            if self.operation.protected and (
                authorization is None
                or authorization.node_id is None
                or found.get("id") != authorization.node_id
                or (folded == _folded(ENQUEUE) and found.get("head") != authorization.head_sha)
            ):
                raise DfxAppError("authorization_mismatch")
        return self._sent("POST", "/graphql", json={"query": query, "variables": found})

    def _sent(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Mapping[str, str | int] | None = None,
        etag: str | None = None,
        recovery: results.Recovery | None = None,
        check: Callable[[], None] | None = None,
    ) -> Answer:
        """One request with the token of the client's key. GitHub carries out nothing of a request it answers with
        `401`: the token is dropped and the same request sent once more with a new one, as the merge writer does
        (`agent_hub.merging.github_writer`); a second `401` is `unauthorized`. Each send of a `recovery`, the first
        and the repeated one, goes out only when the hub's record names it as pending once its token is there. A request
        with a `check` is not sent again here: one check allows one send, so its caller judges and orders it anew."""
        provider = self._provider
        for last in (check is not None, True):
            try:
                token = provider._token(self._key)
            except DfxAppError as error:  # whatever happened to the mint, nothing of this request was carried out
                error.unsent = True
                raise
            if recovery is not None:
                self._check_pending(recovery)
            if check is not None:
                check()
            status, headers, body = provider._send(
                method,
                path,
                f"Bearer {token}",
                json=json,
                params=params,
                etag=etag,
                installation=self._key.installation_id,  # the head read installation's requests count for it (ADR-1914)
            )
            del token
            if status != 401:
                break
            provider._drop(self._key)
            if last:
                raise DfxAppError("unauthorized", status)
        data = _json(body) if body.strip() else None
        return Answer(
            status,
            data,
            _rest_message(body) if status >= 400 else None,
            json=data is not None or body.strip() == b"null",
            etag=headers.get("etag") or "",
            link=headers.get("link") or "",
            size=len(body),
            location=(headers.get("location") or "") if 300 <= status < 400 else "",
        )
