"""The GitHub identity an operation acts with (KOR-47, ADR-078 sections 2 and 3; 03-api.md section 9; 05-runner.md
section 12 step 3).

The human H of ADR-078 is the **task owner** (KONZEPT E-72, ADR-636; `credentials.acting.identity_user`): the agent acts
as the agent of its task, so the identity follows from the task, its workgroup and organization, never from the person
whose prompt or typed text started the turn. H's own records act only while H released them to the session's workgroup
(`acting.released`); an unreleased own record is skipped like a missing one, and when nothing else acts the operation is
refused `identity_unavailable` with the remedy (`acting.NOT_RELEASED`, not held). A session whose owner is not known
acts with no identity (`identity_forbidden`, `acting.OWNER_UNKNOWN`). Every opening of a record goes through
`credentials.acting` (`acting.opened`, `acting.opened_identity`).

**Alarm** (`foreign`, ADR-628): an explicit choice (parameter, session or task; a commit's author or committer; a
subagent's identity) naming another person's personal record is refused as before (`identity_forbidden`, `FORBIDDEN`,
the refusal `usable` gives such a record) and in addition counted (`agent_runner_github_identity_foreign_total`, Grafana
rule `agent-runner-github-identity-foreign`) with the log line `runner.alert github_identity_foreign operation_id=
task_id= session_id= source=`; also in the rounds of the conflict watch and the outcome reads, whose stand-in
operations act for the task; every refusal is counted (the path of a person's own read on their own device without the
alarm was removed with its last producer, ADR-1316 work package P2). A choice stored before ADR-628 that names a
writer's own account stays stored; every step of that task is refused and alerted until a writer of the task chooses
again on the task page - a child session's choice, which comes before the task's and which no endpoint changes, until
that session ends (ADR-628, Consequences). The executors refuse the same at the opening
(`ops.identity_body`), so data written by an older pre-check never reaches another person's token.

**Usable** (`usable`): for an operation of a task in organization O and workgroup W, an identity record is usable by H
when it is H's own (owner = H, source `own`), a company record of O enabled for W (`selection.enabled`, ADR-113) while
H is an active user member of O in the verified membership log (`task_org`), or a company record of the operator's
organization (`config.operator_github_org`, ADR-078 section 7) of another organization than O while H is an active
user member of that organization (`operator`). Never another person's personal record and never another
organization's. **In a private organization** (the `private` flag of O's verified genesis, ADR-113 section 1) only
H's own record is usable: no company record, no default, no operator's account - every `github.*` write acts with the
task owner's released connection, and without one the operation waits for it. An organization whose
log is not loaded counts as private. The owner and its kind come from the verified record (`credentials.identities`);
a hub cannot change them. `usable_in` reads the enablement for one record and calls `usable`.

**Resolution** (`resolve`, run first by every `github.*` pre-check, `resolved(check)`): the first of

1. the operation's parameter `github_identity`, 2. the session's identity, 3. the task's identity (`selection`):
   an explicit choice. A hub that refuses the record with `403` (the device is no reader of its owner) or a record H
   may not use is `identity_forbidden` (not held); a record that is gone (`404`), refused by the verification or does
   not open with a token is `github_not_connected` (held like a missing connection, KOR-25);
4. the workgroup's default, 5. the organization's default: a default H may not use (a personal record, or a record of
   another organization than the task's) is skipped; a default H may use, or whose record cannot be read at all
   (refused by the hub, gone, refused by the verification, or not opening - e.g. while the wrap of the organization's
   `cred` epoch has not reached this device), **holds** the operation (`github_not_connected`): it never falls through
   to H's personal account or the operator's;
6. **signing first** (FIX-03, `_preferred`): for a write of a task's branch (`PREFERRING`: commit, push, rebase,
   branch, pull request, merge base; not a background round, whose stand-in has no `repo`) that names a `repo`, when H's
   primary record does not sign (`own_signs`: neither it nor a record of the same GitHub account H may use holds a
   signing key whose token is that account's), the first
   record H may act with (`own`, or `task_org` enabled for the workgroup) that holds a signing key and whose token may
   write the repository (`keyed_writer`, `may_write`: `GET /repos/{repo}` answers and leaves the push to the token as
   the write types read it, `fork.may_push`, and the account check passes; the cached records first, the owners'
   lists at the hub only when none qualifies), so a commit of the task is signed and never silently unsigned;
7. H's own primary record while released to the workgroup (`acting.opened`, fetched on demand);
8. the operator's account (never in a private organization): the newest company record (header time) of the
   operator's organization whose body has `source:"operator"`, among the cached records of that organization (listed
   at the hub first when none is cached, `identities.known`).

**One identity per prepared merge** (#2596): `github.merge_base` reads the head of the pull request where it is, while
the merge commit and its push go where the acting identity writes, so all three act with one identity that writes the
branch of the head. (a) The pre-check of `github.merge_base` raises `WriterNeeded` when the head is in the repository
itself and the identity may only read it (its writes go to its fork, `fork.route`): `resolved` then takes the record of
step 6 that writes the repository itself (`_writer`, `keyed_writer`) and checks again; an identity chosen explicitly or
by a default is never replaced, and without such a record nothing can write the branch - both are `repo_read_only`
with the next step, before the workspace changes. (b) `github.commit` with `merge: true` and the `github.push` of that
commit act, after their own parameter and before every other step, with the identity the session's preparation was made
with (`_prepared`, `merge_prep.acted`) while H may still use it and it opens; else the order goes on as above. (c) The
merge commit of a head in the repository itself and its push never go to a fork: where the preparation's identity does
not act (it was taken back, another one is named, or for the push the session has no preparation of the commit: it
moved to another device, checked out again, or another session of the task made it) and the order gives an identity
that may only read the repository, the pre-checks of both raise `WriterNeeded` as in (a).

**The repository before a fork** (HOT-33 addendum of 2026-12-31, `branch_home.writes_here`): the pre-checks of
`github.create_branch`, `github.commit`, `github.push` and `github.create_pull_request` raise `WriterNeeded` as well
when the resolved identity may only read the repository and the hub names the company record that writes it
(`WriterNeeded.writer`); `resolved` then acts with exactly that record (`_named`). An own account that signs is thus
replaced where it may only read (step 6 asks only for its signature), and an explicitly chosen one is refused with the
record to name. The same holds for a change of a pull request that record opened (`branch_home.changes_here`), which
GitHub refuses to an account that only reads.

Nothing usable is `github_not_connected` (held; `KEY_MISSING` when H's own record exists but this device holds no `CK`
to open it yet, ADR-470) - on a device that may receive H's credential key (`waiting_helps`, `receives`: the verified
logs make it a `cred` reader of H, or it is a certified platform device while the platform key can bring H's `CK` - a
certified platform device is a `cred` reader of H and seals it, ADR-470; judged again
on logs brought up to the hub's heads when the local copy says no; a refresh that fails or halts leaves the old answer,
held). On any other device H's connection never arrives, whatever H connects: that is `identity_unavailable` at once
(`NOT_READER`, not held), naming the causes and their repairs (no member here, no own workgroup access - also for an
admin, whose inherited read does not count -, ADR-060 admission without own join, a join by an agent that was
disconnected or replaced since and whose organization the person has not confirmed by name, `org catch-up --trust`,
ADR-082 section 9.1 as amended). `github.request_connection` answers the same way (`precheck.verified_connection`). A
hub that cannot be reached while a record is needed is `upstream_error` (a pre-check is not retried; the session may ask
again).

**Revoked author** (ADR-432 section 5): a company record whose author a verified log revokes (`author_revoked`,
`identities._author_key`: an agent that was revoked explicitly) can never verify again by waiting. Whenever the
resolution reaches such a record - an explicit choice, a default or the operator's newest record - the operation fails
at once with `identity_unavailable` and a message that names the record, its organization, the reason and the one
step (an admin connects the account again, `unverifiable`): it is never held and never falls through to another
identity.

**Account check** (`resolved`, ADR-078 section 4): before the type's own pre-check, `GET /user` with the resolved
identity's token must name the GitHub account the record says (`user_id`); another account, or a record without
`user_id`, is `identity_unavailable` (not held: the record must be connected again), `401` is `github_not_connected`
(held), any other failure `upstream_error`. A check that passed is remembered per daemon for the record's version
(`CHECKED`), so a record is asked once per version. A company record in the App form (ADR-681 section 2) is checked
with `GET /app` and its JWT instead, which must name the record's `app_id` (`OTHER_APP` otherwise).

**GitHub App** (ADR-681): a person's record acts with a valid token; a record owned by an organization acts only in
the App form or as the operator's account (a token with `source:"operator"`) - a person's token stored as a company
account does not act (section 7: as an explicit choice it is `github_not_connected` like a record that does not open,
as a default it holds the operation) (`valid_body`, `company_app`); a person's record in the App form never opens
(`credentials.acting`). An App record counts as a signer of its commits (`keyed`: GitHub signs them, FIX-03; a
company record's token signs nothing), and it may write a repository when its installation of that repository grants
`contents: write` (`may_write`, `app_writes`).

The result (`Resolved.data()`, kept in the pre-check data) names the identity (`github_identity`, its owner and kind,
whether it is H's primary record) and H (`acting_user`); the executors open exactly that record
(`ops.identity_client`), and the registration carries `github_identity` (`operations.register`).

`available(conn, operation, session)` is the formal check's cheap answer whether any GitHub identity may exist for the
operation on this device (a cached `github` record of the task owner, any cached identity record, a choice or a
default); the resolution decides.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any

from psycopg import AsyncConnection

from agent_runner.credentials import acting, cache, identities
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.credentials.identities import ORG, USER, Identity
from agent_runner.crypto.log.platform import CERTIFIED
from agent_runner.crypto.log.wraps import cred_readers
from agent_runner.github import app, fork, merge_prep, ops, people, quota, selection
from agent_runner.github.client import TOKEN_RE, GitHubError, settings_for
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.orgs.book import OrgBook, book_for, user_member
from agent_runner.orgs.db import session as store_session
from agent_runner.reconcile import logs, state, wire
from agent_runner.reconcile.engine import Run
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

FORBIDDEN = (
    "The GitHub identity may not be used for this task (another person's account than the task owner's, or a company"
    " account not enabled for this workgroup). Next step: choose another GitHub account or Automatic for the task on"
    " its page, or an admin of the organization enables the company account for this workgroup."
)
HUB_FAILED = "The GitHub identity could not be read from the hub."
OTHER_ACCOUNT = "The GitHub identity's token belongs to another GitHub account than the identity; connect it again."
OTHER_APP = (
    "The GitHub App key of the identity belongs to another App than the identity; an admin of the organization stores"
    " the App again (`github connect --app-id ... --identity <record>`)."
)
ACCOUNT_FAILED = "The GitHub account of the identity could not be checked."
AUTHOR_REVOKED = (
    "The company GitHub account {identity} of organization {org} cannot be used (author_revoked): the agent that"
    " connected it was revoked, so its record no longer verifies. An admin of the organization connects it again"
    " into the same record with the agent tool: agent-platform github connect --org {org} --app-id <app_id>"
    " --private-key <file> --identity {identity} (a GitHub App, ADR-681)"
)
NOT_READER = (
    "The task owner's own GitHub connection can never reach this device: the verified membership logs do not make it"
    " a reader of the owner's credentials, so waiting does not help. The causes and the owner's repair: the owner is"
    " no member of an organization this device serves; the owner has no own access to a workgroup it serves (an"
    " admin's inherited read does not count, also not the owner's own as an admin: the owner gives themselves or asks"
    " an admin for explicit access); an admin admitted the owner without the owner's own join (the owner joins again"
    " with their own invitation); the agent that joined an organization for the owner was replaced or disconnected and"
    " the owner has not confirmed that organization since (the owner confirms it by name with"
    ' `agent-platform org catch-up --org <org_id> --trust "<org name>"`, or in the web app under Settings > Connected'
    " agents > Organizations to confirm; the catch-up then gives this device the owner's credentials). Until then a"
    " company account enabled for this workgroup can act (`github.list_identities`)."
)
USE_WRITER = (
    " Next step: request the operation again with github_identity {identity} ({login}), which may write the repository."
)
NO_WRITER = (
    " Missing: write access of that account to the repository, or a company account of the organization that may write"
    " it, enabled for this workgroup. Do the work that needs none of it and say in your answer what you did not do."
)
OWN, TASK_ORG, OPERATOR = "own", "task_org", "operator"
CHECKED = "github_identity_checked"
OWNER_UNKNOWN = acting.OWNER_UNKNOWN
"""The refusal text of a session whose task owner is not known on this device (one text, `credentials.acting`)."""
ALERT = "github_identity_foreign"
FOREIGN_ATTRIBUTE = "github_identity_foreign"

Check = Callable[[PrecheckRequest], Awaitable[PrecheckResult]]


@dataclass(frozen=True)
class Resolved:
    identity_id: str
    owner: str
    owner_kind: str
    primary: bool
    """The task owner's primary record (`acting.opened`)."""
    source: str
    acting_user: str
    """H of ADR-078: the task owner (ADR-636; the key keeps its name in the pre-check data)."""
    version: int = 0
    """The record's version (the key of the account check)."""
    account: object = None
    """The GitHub account ID the primary record names (`user_id`; `primary` only)."""
    keyed: bool = False
    """The primary record holds a signing key itself (`primary` only, FIX-03)."""
    chosen: bool = field(default=False, compare=False)
    """An explicit choice or a default named the identity: the resolution never replaces it (`_writer`)."""

    def data(self) -> dict[str, Any]:
        return {
            "github_identity": self.identity_id,
            "identity_owner": self.owner,
            "identity_kind": self.owner_kind,
            "identity_primary": self.primary,
            "acting_user": self.acting_user,
        }


CURRENT: ContextVar[Resolved] = ContextVar("github_identity")
"""The identity resolved for the pre-check that is running (`resolved`)."""
KEY_ABSENT: ContextVar[bool] = ContextVar("github_key_absent", default=False)
"""The task owner's own record exists but this device holds no `CK` to open it (the resolution that is running)."""
REFUSED_OWN: ContextVar[str | None] = ContextVar("github_refused_own", default=None)
"""Why the task owner's own record exists but may not act (the resolution that is running): `not_released` (not
released to the session's workgroup) or `owner_left` (the owner no longer writes in it)."""
KEY_MISSING = (
    "The GitHub connection of the task owner exists, but this device has not received the owner's credential key yet;"
    " the operation waits for it and continues by itself once the key arrives."
)
KEY_LATE = (
    "The GitHub identity {identity} may write for this task, but this device has not received its credential key yet;"
    " the operation waits for it and continues by itself once the key arrives."
)


class Held(Exception):
    """A default that H may use but whose record cannot be read: the operation waits (module docstring)."""


class AccountUnread(CheckFailed):
    """The account check (`check_account`) failed for the moment (`GitHubError.retryable`): it says nothing about the
    record."""


@dataclass(frozen=True)
class Writer:
    """The company account the hub named to write the repository (`branch_home`): its record and GitHub's name of it."""

    identity: str
    login: str
    installed: bool = True
    """The hub knows that the App's installation reaches the repository; else `writes` looks first."""


class WriterNeeded(Exception):
    """A pre-check needs an identity that writes the repository itself, and the resolved one may only read it (module
    docstring, "One identity per prepared merge" and "The repository before a fork"); `cause` is the sentence of the
    refusal without its next step, `writer` the account the hub named, None where the resolution finds it itself."""

    def __init__(self, cause: str, writer: Writer | None = None) -> None:
        super().__init__(cause)
        self.cause = cause
        self.writer = writer


def not_connected() -> CheckFailed:
    return CheckFailed("github_not_connected", message=ops.NOT_CONNECTED)


def forbidden() -> CheckFailed:
    return CheckFailed("identity_forbidden", message=FORBIDDEN)


def unverifiable(identity_id: str, org: str) -> CheckFailed:
    """A company record whose author was revoked (module docstring): fails at once, never held."""
    return CheckFailed("identity_unavailable", message=AUTHOR_REVOKED.format(identity=identity_id, org=org))


def revoked(identity_id: str, refused: RecordRefused) -> CheckFailed | None:
    """`unverifiable` for a record refused because its author was revoked, else None (the caller's own answer)."""
    if isinstance(refused, identities.AuthorRevoked):
        return unverifiable(identity_id, refused.owner)
    return None


async def refuse_revoked(context: Any, found: Identity) -> None:
    """`unverifiable` when the cached record `found` no longer verifies because its author was revoked."""
    try:
        await identities.verify(context, found.id, found.owner, found.owner_kind, found.record)
    except RecordRefused as refused:
        failed = revoked(found.id, refused)
        if failed is not None:
            try:
                raise failed from None
            finally:  # no cycle with its traceback (`GitHubClient._ask`)
                del failed


def not_reader() -> CheckFailed:
    return CheckFailed("identity_unavailable", message=NOT_READER)


def not_released() -> CheckFailed:
    """The task owner's own record is not released to the workgroup (not held: only the owner's release helps)."""
    return CheckFailed("identity_unavailable", message=acting.NOT_RELEASED)


def owner_left() -> CheckFailed:
    """The task owner no longer writes in the workgroup, so the owner's own record never acts for the task (not held:
    waiting does not bring the owner back, ADR-636)."""
    return CheckFailed("identity_unavailable", message=acting.OWNER_LEFT)


OWN_REFUSALS = {acting.NOT_RELEASED_REASON: not_released, acting.OWNER_LEFT_REASON: owner_left}
"""The refusal of each reason the task owner's own record may not act for (`acting.opened`)."""


def own_refusal(reason: str | None) -> CheckFailed | None:
    """The refusal of an own record that may not act (`OWN_REFUSALS`), None for any other reason."""
    refusal = OWN_REFUSALS.get(reason or "")
    return None if refusal is None else refusal()


def refused_own(error: Exception) -> str | None:
    """The reason of `OWN_REFUSALS` the error carries, None for any other error."""
    if isinstance(error, CredentialUnavailable) and error.reason in OWN_REFUSALS:
        return error.reason
    return None


@dataclass
class ForeignCount:
    """Refused uses of another person's personal record since the daemon started (`foreign`)."""

    total: int = 0


def foreign_counts(context: Any) -> ForeignCount:
    found = getattr(context, FOREIGN_ATTRIBUTE, None)
    if not isinstance(found, ForeignCount):
        found = ForeignCount()
        setattr(context, FOREIGN_ATTRIBUTE, found)
    return found


def foreign_total(context: Any, _dropped: int) -> int:
    """The metric `agent_runner_github_identity_foreign_total` (`metrics.counters`)."""
    return foreign_counts(context).total


def foreign(context: Any, operation: Any, source: str) -> CheckFailed:
    """Count and log a refused use of another person's personal record (module docstring, "Alarm"); the refusal
    (`forbidden`)."""
    foreign_counts(context).total += 1
    log = getattr(context, "log", None)
    if log is not None:
        log.write(
            f"runner.alert {ALERT} operation_id={getattr(operation, 'id', None)}"
            f" task_id={getattr(operation, 'task_id', None)} session_id={getattr(operation, 'session_id', None)}"
            f" source={source}\n"
        )
        log.flush()
    return forbidden()


def person(operation: Any) -> str:
    """The identity person of an operation: the task owner (`acting.identity_user`), whoever started the turn
    (ADR-636); `CheckFailed` while the owner is not known."""
    user = acting.identity_user(operation)
    if user is None:
        raise CheckFailed("identity_forbidden", message=acting.OWNER_UNKNOWN)
    return user


async def waiting_helps(context: Any, user: str) -> bool:
    """H's connection may still reach this device (`receives`: a `cred` reader of H, or a certified platform device
    while the platform key can bring H's key), judged again on logs brought up to the hub's heads when the local copy
    says no (H's join or agent may not have arrived here yet); a refresh that fails or halts keeps the operation
    waiting as before (module docstring)."""
    return receives(context, user) or not await _refreshed(context) or receives(context, user)


def receives(context: Any, user: str) -> bool:
    """This device may receive H's `CK`: a `cred` reader of H in the verified logs (`cache.eligible`), or - on a
    platform device the verified platform log certifies now (ADR-470) - while a platform device the verified platform
    log certifies now is a `cred` reader of H in the acting organizations: it holds H's current key and seals every new
    epoch for the platform key (`platformkey.sync`). Nothing else seals for the platform key yet (ADR-470 section 6 b),
    and a key of H this device received earlier proves nothing about the epoch H's record needs, so without such a
    reader H's key never arrives here and the person must repair the membership (`NOT_READER`)."""
    if cache.eligible(context, user):
        return True
    book = book_for(context)
    platform = book.platform_state
    if book.org_device or not book.certified or platform is None:
        return False
    orgs = book.acting_orgs()
    states = [log.state for org in orgs if (log := book.log(org)) is not None]
    excluded = {device for org in orgs for device in book.excluded(org)}
    return any(platform.status(device) == CERTIFIED for device in cred_readers(states, user, excluded))


async def _refreshed(context: Any) -> bool:
    """The desired state and the logs up to the hub's heads (the steps of `quota.subscription`'s refresh)."""
    sync = runtime(context)
    if sync is None:  # not enrolled: no hub to ask, the operation keeps waiting
        return False
    run = Run(context=context, sync=sync, book=book_for(context))
    try:
        await state.fetch_state(run)
        if run.halted is None:
            await logs.sync_logs(run)
    except (HubRefusal, HubTransportError, wire.ResponseInvalid):
        return False
    return run.halted is None


def operator_org(context: Any) -> str | None:
    """`OPERATOR_GITHUB_ORG` (ADR-078 section 7), None while unset."""
    found: str | None = context.config.operator_github_org
    return found


async def loaded(context: Any) -> OrgBook:
    book = book_for(context)
    async with store_session(context.pool) as conn:
        await book.ensure_loaded(conn)
    return book


def member(book: OrgBook, org: str, user: str) -> bool:
    """`user` is an active user member of the acting org `org` (`orgs.book.user_member`)."""
    return user_member(book, org, user)


def private(book: OrgBook, org_id: str) -> bool:
    """The organization is a private one (module docstring; True while its log is not loaded)."""
    log = book.log(org_id)
    return log is None or log.state.private


def usable(
    context: Any, book: OrgBook, owner: str, owner_kind: str, *, user: str, org_id: str, enabled: bool
) -> str | None:
    """Why `user` may use a record of `owner` in a task of `org_id` (`own`, `task_org`, `operator`), else None;
    `enabled`: the record is enabled for the task's workgroup."""
    if owner_kind == USER:
        return OWN if owner == user else None
    if private(book, org_id):
        return None
    if owner == org_id:
        return TASK_ORG if enabled and member(book, org_id, user) else None
    operator = operator_org(context)
    if operator is not None and owner == operator and member(book, operator, user):
        return OPERATOR
    return None


async def usable_in(context: Any, book: OrgBook, found: Identity, *, user: str, session: Any) -> str | None:
    """`usable` for the record `found` in the session's task (the enablement read from the store)."""
    async with store_session(context.pool) as conn:
        enabled = await selection.enabled(conn, found.id, session.wg_id)
    return usable(context, book, found.owner, found.owner_kind, user=user, org_id=session.org_id, enabled=enabled)


def valid_token(body: Mapping[str, Any]) -> bool:
    token = body.get("token")
    return isinstance(token, str) and TOKEN_RE.fullmatch(token) is not None


def company_app(body: Mapping[str, Any], owner_kind: str) -> bool:
    """The body is a GitHub App in the App form of a company record (ADR-681 section 1): only a record owned by an
    organization; a person's record in the App form never counts."""
    return owner_kind == ORG and app.app_of(body) is not None


def valid_body(body: Mapping[str, Any], owner_kind: str) -> bool:
    """The body can act (ADR-681 section 7): a person's record with a valid token; a record owned by an organization
    only as its GitHub App (`company_app`) or as the operator's account (a valid token with `source:"operator"`,
    ADR-078 section 7) - a person's token stored as a company account no longer acts."""
    if owner_kind == ORG:
        return company_app(body, owner_kind) or (valid_token(body) and body.get("source") == "operator")
    return valid_token(body)


async def opens(context: Any, operation: Any, found: Identity, *, operator: bool = False) -> bool:
    """The record opens for the operation with a token or as a company record's App (and, with `operator`, is the
    operator's token); a company record whose author was revoked is `unverifiable` (module docstring). The task
    owner's own record that is not released to the workgroup, or whose owner no longer writes in it, is refused with
    its text (`own_refusal`); a primary record the hub refuses to answer is no missing release, so that record does not
    open (held as not connected, like any record the hub refuses)."""
    try:
        async with acting.opened_identity(context, operation, found) as body:
            if operator:
                return valid_token(body) and body.get("source") == "operator"
            return valid_body(body, found.owner_kind)
    except CredentialUnavailable as unavailable:
        if unavailable.code == identities.AUTHOR_REVOKED:
            raise unverifiable(found.id, found.owner) from None
        refusal = own_refusal(refused_own(unavailable))
        if refusal is not None:
            try:
                raise refusal from None
            finally:  # no cycle with its traceback (`GitHubClient._ask`)
                del refusal
        return False
    except HubRefusal:
        return False


async def _explicit(
    context: Any, book: OrgBook, request: PrecheckRequest, user: str, identity_id: str, *, chosen_by: str
) -> Resolved:
    try:
        found = await identities.meta(context, identity_id)
    except HubRefusal as refusal:
        raise (forbidden() if refusal.status == 403 else not_connected()) from None
    except RecordRefused as refused:
        raise (revoked(identity_id, refused) or not_connected()) from None
    if found is None:
        raise not_connected()
    if found.owner_kind == USER and found.owner != user:
        raise foreign(context, request.operation, chosen_by)
    source = await usable_in(context, book, found, user=user, session=request.session)
    if source is None:
        raise forbidden()
    if not await opens(context, request.operation, found):
        raise not_connected()
    return Resolved(found.id, found.owner, found.owner_kind, False, source, user, found.version)


async def _default(
    context: Any, book: OrgBook, request: PrecheckRequest, user: str, identity_id: str
) -> Resolved | None:
    """The default's identity; None when H may not use it (skipped); `Held` when it cannot be read."""
    try:
        found = await identities.meta(context, identity_id)
    except RecordRefused as refused:
        raise (revoked(identity_id, refused) or Held()) from None
    except HubRefusal:
        raise Held from None
    if found is None:
        raise Held
    org = request.session.org_id
    source = await usable_in(context, book, found, user=user, session=request.session)
    if found.owner_kind != ORG or found.owner != org or source is None:
        return None
    if not await opens(context, request.operation, found):
        raise Held
    return Resolved(found.id, found.owner, found.owner_kind, False, source, user, found.version)


async def primary(context: Any, operation: Any) -> Resolved | None:
    """The task owner's own primary record when it opens with a token and is released to the workgroup. A record this
    device cannot open for want of the owner's `CK` is remembered for the message (`KEY_MISSING`, ADR-470 §6 d), one
    that may not act - not released, or its owner no longer writes in the workgroup - likewise (`REFUSED_OWN`)."""
    try:
        async with acting.opened(context, operation, "github") as body:
            if not valid_token(body):
                return None
            account, key = body.get("user_id"), isinstance(body.get("signing_key"), dict)
    except (CredentialUnavailable, HubRefusal) as unavailable:
        if isinstance(unavailable, CredentialUnavailable) and unavailable.reason == "key_missing":
            KEY_ABSENT.set(True)
        reason = refused_own(unavailable)
        if reason is not None:
            REFUSED_OWN.set(reason)
        return None
    async with store_session(context.pool) as conn:
        record_id = await acting.primary_record_id(conn, operation)
        version = await acting.cached_version(conn, operation, "github")
    user = acting.identity_user(operation)
    if record_id is None or version is None or user is None:  # purged in between
        return None
    return Resolved(record_id, user, USER, True, OWN, user, version, account, key)


async def _operator(context: Any, book: OrgBook, request: PrecheckRequest, user: str) -> Resolved | None:
    org = operator_org(context)
    if org is None or not member(book, org, user) or private(book, request.session.org_id):
        return None
    found = await identities.known(context, org)
    for item in sorted(found, key=lambda item: str(item.record["header"]["ts"]), reverse=True):
        if await opens(context, request.operation, item, operator=True):
            # a company record of an organization H is a member of: `task_org` when it is the task's own organization
            # and enabled for the workgroup, else the operator's account of E-06
            source = await usable_in(context, book, item, user=user, session=request.session)
            return Resolved(item.id, item.owner, item.owner_kind, False, source or OPERATOR, user, item.version)
    return None


@dataclass(frozen=True)
class Keyed:
    """A record holding a signing key that the task owner may use (`keyed`, FIX-03)."""

    found: Identity
    source: str | None
    """Why the task owner may act with it (`usable`, with the workgroup's enablement); None: it only lends its key to
    commits of its own GitHub account (FIX-02, the owner is checked, not the record's enablement)."""
    account: int
    login: str

    def data(self, user: str) -> dict[str, Any]:
        """The pre-check data that opens the record (`Resolved.data`)."""
        return Resolved(self.found.id, self.found.owner, self.found.owner_kind, False, "", user).data()


def signer_owners(context: Any, book: OrgBook, user: str, org_id: str) -> list[str]:
    """The owners whose records may sign for the task owner (FIX-02): the user, the task's organization and the
    operator's organization while the user may use their records (`usable`; never in a private organization)."""
    owners = [user]
    for owner in dict.fromkeys(item for item in (org_id, operator_org(context)) if item is not None):
        if usable(context, book, owner, ORG, user=user, org_id=org_id, enabled=True) is not None:
            owners.append(owner)
    return owners


async def keyed(context: Any, operation: Any, session: Any, book: OrgBook, *, listed: bool = False) -> list[Keyed]:
    """Every cached record of a `signer_owners` owner that opens with a valid token and login, holds a signing key and
    is no copy of the operator's token, or is a company record's App (GitHub signs its commits, ADR-681 section 4)
    (FIX-03), in the order of the owners and then by ID. `listed`: every owner's
    list is read at the hub first (`identities.sync_owner`), so a record added at the hub since the cache was filled
    is found; else only an owner with nothing cached is listed (`identities.known`)."""
    user = str(acting.identity_user(operation))
    owners = signer_owners(context, book, user, session.org_id)
    for owner in owners:  # a failing list is logged; the cache is looked at all the same
        await (identities.sync_owner if listed else identities.known)(context, owner)
    async with store_session(context.pool) as conn:
        records = [found for owner in owners for found in await identities.cached_of(conn, owner)]
    out: list[Keyed] = []
    for found in records:
        try:
            async with acting.opened_identity(context, operation, found) as body:
                named = people.login_of(body)
                # an App record signs through GitHub (ADR-681 section 4): it counts as a signer of its commits
                # a company record signs only as its App: a token there acts only as the operator's account, which
                # is no signer of this list (ADR-681 section 7, `valid_body`)
                signer = isinstance(body.get("signing_key"), dict) and valid_token(body) and found.owner_kind != ORG
                key = signer or company_app(body, found.owner_kind)
                copy = body.get("source") == "operator"
        except (CredentialUnavailable, HubRefusal):
            continue
        if named is None or not key or copy:
            continue
        source = await usable_in(context, book, found, user=user, session=session)
        out.append(Keyed(found, source, named[0], named[1]))
    return out


async def may_write(context: Any, operation: Any, item: Keyed, repo: str, *, through_fork: bool = False) -> bool:
    """The token is the record's account at GitHub (`check_account`, asked once per record version) and - for a
    company record's App - its installation of `repo` grants `contents: write` (`app_writes`), else `GET
    /repos/{repo}` with the token answers and leaves the push to it (`fork.may_push`, as the write types read it). With
    `through_fork` a write through the identity's fork counts as well, as the write types decide it (`fork.route`,
    HOT-33: `repo_read_only` when neither is possible). The answers are kept by the client's response cache (HOT-52:
    asked again with `If-None-Match`, a `304` is not counted). Any failure is False."""
    data = item.data(str(acting.identity_user(operation)))
    try:
        await check_account(context, operation, data, item.found.version)
        async with ops.identity_body(context, operation, data) as body:
            found = app.app_of(body) if item.found.owner_kind == ORG else None
            if found is not None:  # an App writes what its installation of the repository may write (FIX-03)
                return await app_writes(context, found, repo)
        async with ops.identity_client(context, operation, data) as client:
            answer = ops.obj((await client.request("GET", f"/repos/{repo}")).data)
            if not through_fork:
                return fork.may_push(answer)  # only an explicit `push` false is no
            await fork.route(client, repo, answer)
            return True
    except (CheckFailed, GitHubError, ops.NotConnected, app.NotInstalled):
        return False


async def app_writes(context: Any, found: app.App, repo: str) -> bool:
    """The App's installation of `repo` grants `contents: write` (`app.may_write`); the installation and its
    permissions are kept by the daemon's `AppTokens`. `app.NotInstalled` when the App is not installed there."""
    settings = settings_for(context)
    async with ops.jwt_client(context, found) as signer:
        _number, granted = await app.tokens_for(settings).installation(signer, found, repo, settings.wall())
    return app.may_write(granted)


async def app_operates(context: Any, found: app.App, operation: Any, repo: str) -> bool:
    """The App's installation that reaches `repo` itself (`AppTokens.reached`) grants what the operation writes there
    (`app.may_operate`); `app.NotInstalled` when none reaches it, also one on selected repositories of the owner."""
    settings = settings_for(context)
    async with ops.jwt_client(context, found) as signer:
        _number, granted = await app.tokens_for(settings).reached(signer, found, repo, settings.wall())
    return app.may_operate(granted, app.scope_of(operation))


async def signs_for(context: Any, operation: Any, item: Keyed, account: object) -> bool:
    """The keyed record lends its key to commits of GitHub account `account`: it names that account and its token is
    that account's at GitHub (`check_account`), as `commit.account_signer` requires (FIX-02)."""
    if item.account != account:
        return False
    try:
        await check_account(context, operation, item.data(str(acting.identity_user(operation))), item.found.version)
    except CheckFailed:
        return False
    return True


SCANS: ContextVar[dict[tuple[str, bool], Keyed | None] | None] = ContextVar("github_keyed_writers", default=None)
"""The writers `keyed_writer` found in the running pre-check, by repository and `through_fork` (`resolved` opens it):
the resolution's preference and a refusal's next step scan once."""


async def keyed_writer(
    context: Any,
    operation: Any,
    session: Any,
    book: OrgBook,
    repo: str,
    *,
    skip: str | None = None,
    through_fork: bool = False,
) -> Keyed | None:
    """The first record the task owner may act with (`own` or `task_org`; the operator's account only stands in for
    a person without an own account) that holds a signing key and may write `repo` (`may_write`, with `through_fork`
    also through its fork); `skip`: a record ID left out. In a pre-check the first answer for `repo` is kept (`SCANS`)
    and reused whenever it is not the record left out."""
    key = (repo, through_fork)
    scans = SCANS.get()
    if scans is not None and key in scans:
        kept = scans[key]
        if kept is None or kept.found.id != skip:
            return kept
    found = None
    for listed in (False, True):  # the cached records first; the owners' lists at the hub only when none qualifies
        for item in await keyed(context, operation, session, book, listed=listed):
            acts = item.source in (OWN, TASK_ORG) and item.found.id != skip
            if acts and await may_write(context, operation, item, repo, through_fork=through_fork):
                found = item
                break
        if found is not None:
            break
    if scans is not None and skip is None:
        scans[key] = found
    return found


async def own_signs(context: Any, operation: Any, session: Any, book: OrgBook, own: Resolved) -> bool:
    """Commits of the task owner's primary record are signed: the record holds a key, or a cached record of the same
    GitHub account that the user may use does and its token is that account's (`signs_for`, FIX-02)."""
    if own.keyed:
        return True
    for item in await keyed(context, operation, session, book):
        if await signs_for(context, operation, item, own.account):
            return True
    return False


PREFERRING = frozenset(
    {
        "github.commit",
        "github.push",
        "github.rebase",
        "github.create_branch",
        "github.create_pull_request",
        "github.merge_base",
    }
)
"""The types that write a task's branch or open its pull request: they act with the identity that signs the task's
commits (`_preferred`). Reads and comments keep the order of ADR-078."""


async def _preferred(request: PrecheckRequest, book: OrgBook, own: Resolved | None) -> Resolved | None:
    """FIX-03: without an explicit choice or default, a write of a task's branch (`PREFERRING`) prefers an identity
    whose commits are signed and that may write the repository - the primary record when it signs, else such a record
    of the user or of the task's organization (enabled for the workgroup). Only a record that writes the repository
    itself is taken, never one that writes through its fork: the task's branch and pull request stay where they are.
    None: none applies (the order goes on as before)."""
    repo = request.params.get("repo")
    if request.operation.type not in PREFERRING or not isinstance(repo, str):
        return None
    context, operation, session = request.context, request.operation, request.session
    if own is not None and await own_signs(context, operation, session, book, own):
        return None
    found = await keyed_writer(context, operation, session, book, repo)
    return None if found is None else _acting_as(operation, found)


def _acting_as(operation: Any, found: Keyed) -> Resolved:
    """The resolution's answer for a record of `keyed_writer`."""
    item, user = found.found, str(acting.identity_user(operation))
    return Resolved(item.id, item.owner, item.owner_kind, False, str(found.source), user, item.version)


async def _named(request: PrecheckRequest, found: Resolved, cause: str, writer: Writer) -> Resolved:
    """Exactly the record the hub named to write the repository in place of `found` (`branch_home`); no other one is
    looked for (`_record`). Where `found` was chosen, the refusal names the record."""
    if found.chosen:
        step = USE_WRITER.format(identity=writer.identity, login=writer.login)
        raise CheckFailed("repo_read_only", message=cause + step)
    return await _record(request, cause, writer)


async def _record(request: PrecheckRequest, cause: str, writer: Writer) -> Resolved:
    """The record the hub named, as this device may use it. One whose key is still on its way to this device holds the
    operation (`KEY_LATE`); a hub that cannot answer now is `upstream_error`; a record this device may not use or never
    opens is `repo_read_only` with what is missing."""
    context, user = request.context, person(request.operation)
    record: Identity | None = None
    try:
        record = await identities.meta(context, writer.identity)
        if record is None:
            raise _no_writer(cause)
        source = await usable_in(context, await loaded(context), record, user=user, session=request.session)
        if source is None:
            raise _no_writer(cause)
        async with acting.opened_identity(context, request.operation, record) as body:
            if not valid_body(body, record.owner_kind):
                raise _no_writer(cause)
    except RecordRefused as refused:
        raise (revoked(writer.identity, refused) or _no_writer(cause)) from None
    except HubRefusal as refusal:
        if cache.passing(refusal):
            raise CheckFailed("upstream_error", message=HUB_FAILED) from None
        raise _no_writer(cause) from None
    except CredentialUnavailable as unavailable:
        if unavailable.code == identities.AUTHOR_REVOKED and record is not None:
            raise unverifiable(record.id, record.owner) from None
        if unavailable.reason == "key_missing" and record is not None and cache.eligible(context, record.owner):
            late = KEY_LATE.format(identity=writer.identity)
            raise CheckFailed("github_not_connected", message=late) from None
        raise _no_writer(cause) from None
    return Resolved(record.id, record.owner, record.owner_kind, False, source, user, record.version)


async def writes(request: PrecheckRequest, writer: Writer, repo: str) -> bool:
    """Whether the App of the record the hub named may write `repo`, asked with that App alone (`app_operates`) where
    the hub keeps no answer of GitHub about its installation (`Writer.installed`). A record this device may not use, or
    never opens, does not. A failure of the moment is no answer: the operation is held, or `upstream_error` without the
    hub."""
    context, operation = request.context, request.operation
    try:
        found = await _hub_answered(_record(request, "", writer))
        data = found.data()
        await check_account(context, operation, data, found.version)
        async with ops.identity_body(context, operation, data) as body:
            installed = app.app_of(body)
            return installed is not None and await app_operates(context, installed, operation, repo)
    except AccountUnread:
        quota.unavailable()
        raise
    except CheckFailed as failed:
        if failed.code == "upstream_error" or failed.message == KEY_LATE.format(identity=writer.identity):
            raise
    except GitHubError as error:
        if error.retryable:
            quota.unavailable()
            raise CheckFailed("upstream_error", message=ACCOUNT_FAILED) from None
    except (ops.NotConnected, app.NotInstalled):
        pass
    return False


def _no_writer(cause: str) -> CheckFailed:
    """No account of the task writes the repository on this device: the refusal with what is missing."""
    return CheckFailed("repo_read_only", message=cause + NO_WRITER)


async def _writer(request: PrecheckRequest, found: Resolved, needed: WriterNeeded) -> Resolved:
    """The identity that writes the repository itself in place of `found`, which may only read it (`WriterNeeded`,
    module docstring): the record the hub named (`_named`), else that of `keyed_writer`; `repo_read_only` with the next
    step when there is none, or when `found` was chosen - the refusal then names that record."""
    if needed.writer is not None:
        return await _named(request, found, needed.cause, needed.writer)
    context, operation, session = request.context, request.operation, request.session
    repo = str(request.params["repo"])
    book = await loaded(context)
    writer = await keyed_writer(context, operation, session, book, repo, skip=found.identity_id)
    if writer is None:
        raise _no_writer(needed.cause)
    if found.chosen:
        step = USE_WRITER.format(identity=writer.found.id, login=writer.login)
        raise CheckFailed("repo_read_only", message=needed.cause + step)
    return _acting_as(operation, writer)


async def _prepared(request: PrecheckRequest, book: OrgBook, user: str) -> Resolved | None:
    """The identity the session's preparation was made with, for its merge commit and the push of that commit (module
    docstring, "One identity per prepared merge"); None for every other operation, without such a preparation, or when
    H may no longer use the record or it does not open (the order goes on: the merge commit of a head in the
    repository and its push never go to a fork, `commit._merge_here`, `push._merge_here`)."""
    context, operation, params = request.context, request.operation, request.params
    merging = operation.type == "github.commit" and params.get("merge") is True
    if not merging and operation.type != "github.push":
        return None
    commit = None if merging else str(params.get("commit_sha"))
    async with store_session(context.pool) as conn:
        kept = await merge_prep.acted(
            conn, request.session.id, str(params.get("repo")), branch=str(params.get("branch")), commit_sha=commit
        )
    if kept is None:
        return None
    own = await primary(context, operation)
    if own is not None and own.identity_id == kept:
        return own
    try:
        found = await identities.meta(context, kept)
        source = None if found is None else await usable_in(context, book, found, user=user, session=request.session)
        if found is None or source is None or not await opens(context, operation, found):
            return None
    except (CheckFailed, HubRefusal, RecordRefused):
        return None
    return Resolved(found.id, found.owner, found.owner_kind, False, source, user, found.version)


async def resolve(request: PrecheckRequest) -> Resolved:
    """The identity of a `github.*` operation (module docstring); `CheckFailed` otherwise."""
    context, operation, session = request.context, request.operation, request.session
    user = person(operation)
    async with store_session(context.pool) as conn:
        picked = await selection.choices(conn, session)
        wg_default, org_default = await selection.defaults(conn, session.org_id, session.wg_id)
    if picked is None:
        raise not_connected()  # a subagent session whose identity is not known yet: wait for it
    book = await loaded(context)
    chosen = (("param", request.params.get("github_identity")), ("session", picked.session), ("task", picked.task))
    prepared = None if chosen[0][1] is not None else await _prepared(request, book, user)
    if prepared is not None:
        return prepared
    for chosen_by, explicit in chosen:
        if explicit is not None:
            named = await _explicit(context, book, request, user, str(explicit), chosen_by=chosen_by)
            return replace(named, chosen=True)
    try:
        for default in (wg_default, org_default):
            found = None if default is None else await _default(context, book, request, user, default)
            if found is not None:
                return replace(found, chosen=True)
    except Held:
        raise not_connected() from None
    KEY_ABSENT.set(False)
    REFUSED_OWN.set(None)
    own = await primary(context, operation)
    found = await _preferred(request, book, own) or own or await _operator(context, book, request, user)
    refusal = None if found is not None else own_refusal(REFUSED_OWN.get())
    if refusal is not None:
        try:
            raise refusal  # only the owner's release or write access helps: not held
        finally:
            del refusal
    if found is None:
        # waiting helps only a device that may receive H's credential key; any other never receives H's connection
        if not await waiting_helps(context, user):
            raise not_reader()
        raise CheckFailed("github_not_connected", message=KEY_MISSING) if KEY_ABSENT.get() else not_connected()
    return found


async def check_account(context: Any, operation: Any, data: Mapping[str, Any], version: int) -> None:
    """`GET /user` with the identity's token names the record's GitHub account; for a company record's App `GET /app`
    with its JWT names the record's App ID (module docstring)."""
    key = (str(data["github_identity"]), version)
    checked: set[tuple[str, int]] | None = getattr(context, CHECKED, None)
    if checked is None:
        checked = set()
        setattr(context, CHECKED, checked)
    if key in checked:
        return
    account: object
    try:
        async with ops.identity_body(context, operation, data) as body:
            found = app.app_of(body) if data.get("identity_kind") == ORG else None
            if found is not None:  # the App: `GET /app` with its JWT names the record's App ID (ADR-681 section 2)
                account = found.app_id
                async with ops.jwt_client(context, found) as client:
                    answer = await client.request("GET", "/app")
            else:
                account = body.get("user_id")
                async with ops.client_of(context, body, str(data["identity_owner"])) as client:
                    answer = await client.request("GET", "/user")
        named = ops.obj(answer.data).get("id")
    except ops.NotConnected:
        raise not_connected() from None
    except GitHubError as error:
        if error.kind == "unauthorized":
            raise not_connected() from None
        failed = AccountUnread if error.retryable else CheckFailed
        raise failed("upstream_error", message=ops.SSO_REQUIRED if error.sso else ACCOUNT_FAILED) from None
    if not same_account(named, account):
        raise CheckFailed("identity_unavailable", message=OTHER_ACCOUNT if found is None else OTHER_APP)
    checked.add(key)


def same_account(named: object, account: object) -> bool:
    """GitHub's answer names the account ID a record holds (a record without one never matches)."""
    return isinstance(account, int) and not isinstance(account, bool) and named == account


def current() -> Resolved:
    """The identity of the running pre-check (`resolved`)."""
    return CURRENT.get()


async def _hub_answered(resolution: Awaitable[Resolved]) -> Resolved:
    """The resolution's answer; a hub that cannot be reached meanwhile is `upstream_error`."""
    try:
        return await resolution
    except HubTransportError:
        raise CheckFailed("upstream_error", message=HUB_FAILED) from None


def resolved(check: Check) -> Check:
    """`check` after the resolution and the account check; its data gains `Resolved.data()` (`__wrapped__` is
    `check`). A check that needs an identity that writes the repository itself (`WriterNeeded`) runs once more with
    that one (`_writer`)."""

    async def checked(request: PrecheckRequest, found: Resolved) -> PrecheckResult:
        await check_account(request.context, request.operation, found.data(), found.version)
        token = CURRENT.set(found)
        try:
            result = await check(request)
        finally:
            CURRENT.reset(token)
        return PrecheckResult(dedupe=result.dedupe, data={**result.data, **found.data()})

    @functools.wraps(check)
    async def run(request: PrecheckRequest) -> PrecheckResult:
        scans = SCANS.set({})  # one scan for keyed writers per pre-check (FIX-03)
        try:
            found = await _hub_answered(resolve(request))
            try:
                return await checked(request, found)
            except WriterNeeded as needed:
                found = await _hub_answered(_writer(request, found, needed))
            try:
                return await checked(request, found)
            except WriterNeeded as needed:  # its right to write ended since `may_write` read it
                raise _no_writer(needed.cause) from None
            except AccountUnread:  # GitHub did not answer now: held and checked again (HOT-52), never sent elsewhere
                quota.unavailable()
                raise
        finally:
            SCANS.reset(scans)

    return run


async def available(conn: AsyncConnection[Any], operation: Any, session: Any) -> bool:
    """See the module docstring (the formal check of a `github.*` type, `operations.checks` step 5)."""
    if await acting.cached_version(conn, operation, "github") is not None:
        return True
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM runner.github_identity_cache)"
        " OR EXISTS (SELECT 1 FROM runner.github_selection WHERE (session_id = %s OR task_id = %s)"
        " AND (github_identity IS NOT NULL OR task_github_identity IS NOT NULL))"
        " OR EXISTS (SELECT 1 FROM runner.github_default WHERE (scope = 'wg' AND scope_id = %s)"
        " OR (scope = 'org' AND scope_id = %s))",
        (session.id, session.task_id, session.wg_id, session.org_id),
    )
    return bool((await cur.fetchone() or (False,))[0])
