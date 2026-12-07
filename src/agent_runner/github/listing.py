"""`github.list_identities` (KOR-47, ADR-078 section 3; 03-api.md section 9; `contracts/ops/objects.json`
`result_github_list_identities`): which GitHub identities the human the session works for may use in this task, which
one applies now and which humans may be named as co-authors.

The human is the task owner (`identity.person`, `credentials.acting.identity_user`, ADR-628); an operation without
acting user (HOT-14) is refused `github_not_connected` like every `github.*` type (the pipeline rejects it before),
one whose owner is not known `identity_forbidden`.

Pre-check (`check`, no connection needed, refuses only an operation without acting user or owner): the task owner
(`acting_user`, the human of ADR-078) and the identity the resolution picks now (`identity.resolve`; its data, so the
registration names it); none when nothing resolves or the hub cannot be asked.

Executor (`execute`; its only GitHub requests are the account checks of keyed records, `GET /user` once per record
version, FIX-03):

- `acting_user` (the task owner, ADR-628), `current` (the identity of the pre-check, null when none);
- `identities`: every identity the device knows that the task owner may use (`identity.usable`) and that opens with
  a valid login (`credentials.acting`): the owner's own primary record, the records named by the session's and task's
  choice and by the workgroup's and organization's default, and every cached identity record. The records of the
  task owner, the task organization and the operator organization (`identity.signer_owners`) are listed at the hub
  on **every** call (`identity.keyed` with `listed`, FIX-03): before, an owner was listed only while nothing of it was
  cached, so a record added later (a company account connected with a signing key) stayed missing until the owner's
  `credentials` hint reached the device. A company record in the App form (ADR-681) is listed with its bot login
  `<slug>[bot]`. `source` says why it is usable (`own`, `task_org`, `operator`), `signing` whether its commits are
  signed: the body holds a signing key, it is a company record's App (GitHub signs), or a record of the same GitHub
  account that the user may use holds one whose token is that account's (FIX-02, `commit.account_signer`). In a
  private organization this is the user's own records only (`identity.usable`, ADR-113);
- `co_authors`: every author of a delivered prompt of the task stored on this device (`acting.instructors`; the task
  owner through the prompt that created the task) whose own primary identity is no copy of the operator's account
  (`people.account`: login and account ID only, never the token), with its login.

Both lists hold at most 100 entries (the contract's bound), in the order above.
"""

from __future__ import annotations

from typing import Any

from agent_runner.credentials import acting, identities
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.credentials.identities import Identity
from agent_runner.github import identity, people, selection
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.http import HubRefusal, HubTransportError

MAX_ENTRIES = 100


async def check(request: PrecheckRequest) -> PrecheckResult:
    user = identity.person(request.operation)
    try:
        found = await identity.resolve(request)
    except (CheckFailed, HubTransportError):
        return PrecheckResult(data={"acting_user": user})
    return PrecheckResult(data=found.data())


def _entry(found: Identity, source: str, body: dict[str, Any], accounts: set[int]) -> dict[str, Any] | None:
    named = people.login_of(body)
    if named is None or not identity.valid_body(body, found.owner_kind):
        return None
    signs = isinstance(body.get("signing_key"), dict) or identity.company_app(body, found.owner_kind)
    return {
        "id": found.id,
        "login": named[1],
        "owner_kind": found.owner_kind,
        "owner_id": found.owner,
        "primary": found.primary,
        # FIX-03: commits of the identity are signed - its own key, GitHub for an App (ADR-681), or a key of its
        # GitHub account (FIX-02)
        "signing": signs or named[0] in accounts,
        "source": source,
    }


async def _own_primary(ctx: OperationContext, accounts: set[int]) -> dict[str, Any] | None:
    found = await identity.primary(ctx.context, ctx.operation)
    if found is None:
        return None
    try:
        async with acting.opened(ctx.context, ctx.operation, "github") as body:
            meta = Identity(found.identity_id, found.owner, identities.USER, True, found.version, {})
            return _entry(meta, identity.OWN, body, accounts)
    except (CredentialUnavailable, HubRefusal):
        return None


async def _named(ctx: OperationContext, user: str, identity_id: str, accounts: set[int]) -> dict[str, Any] | None:
    session = ctx.session
    try:
        found = await identities.meta(ctx.context, identity_id)
        if found is None:
            return None
        book = await identity.loaded(ctx.context)
        source = await identity.usable_in(ctx.context, book, found, user=user, session=session)
        if source is None:
            return None
        async with acting.opened_identity(ctx.context, ctx.operation, found) as body:
            return _entry(found, source, body, accounts)
    except (CredentialUnavailable, HubRefusal, RecordRefused):
        return None


async def execute(ctx: OperationContext) -> dict[str, Any]:
    session = ctx.session
    try:
        user = identity.person(ctx.operation)
    except CheckFailed as refused:
        raise OperationFailed(refused.code, message=refused.message) from None
    current = ctx.data.get("github_identity")
    book = await identity.loaded(ctx.context)
    # FIX-03: every owner's list is read at the hub on each call, so a record added since the cache was filled is
    # listed at once (before, an owner with anything cached was never listed again until its `credentials` hint)
    accounts: set[int] = set()
    for item in await identity.keyed(ctx.context, ctx.operation, session, book, listed=True):
        try:  # a key signs only for the account its token is at GitHub (`commit.account_signer`)
            await identity.check_account(ctx.context, ctx.operation, item.data(user), item.found.version)
        except CheckFailed:
            continue
        accounts.add(item.account)
    async with store_session(ctx.context.pool) as conn:
        picked = await selection.choices(conn, session)
        wg_default, org_default = await selection.defaults(conn, session.org_id, session.wg_id)
        known = await identities.cached_ids(conn)
        humans = await acting.instructors(conn, session.task_id)
    named = [] if picked is None else [picked.session, picked.task]
    listed: list[dict[str, Any]] = []
    own = await _own_primary(ctx, accounts)
    if own is not None:
        listed.append(own)
    for identity_id in (*named, wg_default, org_default, *known):
        if identity_id is None or any(item["id"] == identity_id for item in listed):
            continue
        entry = await _named(ctx, user, identity_id, accounts)
        if entry is not None:
            listed.append(entry)
    co_authors = []
    for human in humans:
        found = await people.account(ctx.context, human)
        if found is not None:
            co_authors.append({"user_id": human, "login": found[1]})
    return {
        "acting_user": user,
        "current": current if isinstance(current, str) else None,
        "identities": listed[:MAX_ENTRIES],
        "co_authors": co_authors[:MAX_ENTRIES],
    }
