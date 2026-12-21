"""How the central executor opens the credential of a session's access order for the relay (ADR-538 section 3a,
"Access kinds and credentials"; ADR-818 section 5: the check of the order, executed at the relay).

- `own` (`subscription`, `api_key`): the owner's record of the injection's kind through the executor's credential
  cache (`credentials.cache.opened`, the platform key of ADR-470 section 3); a body of a further subscription is no
  own access (`missing`). The same for the second agent program's family `openai` (owner decision of 2026-12-14,
  ADR-538 section 3 as amended): its records `openai_api_key` and `openai_subscription` are the owner's under `CK`
  and open on this path exactly as the first program's, the subscription with the login's account
  (`provision.owner_account`, which its injection sends as `chatgpt-account-id`; a login without it does not open).
- `shared` (`subscription`): the further subscription `subscription_id`, fetched and verified
  (`credentials.subscriptions`), its token current (`expires_at`), and its **sealed** use allowing the session's
  organization by the one rule of the runner (`model.operator.sealed_use_allows`: `orgs` names it, or `pool` while
  the record's owner holds the role `operator` and the platform log grants the organization the operator's
  subscriptions; from the verified platform state, no token directory): else `sealed_use`. For a session of an
  admin's private organization while the hub's switch `admin_private_accesses` is on, an organization its owner is an
  active admin of by this executor's verified logs counts as well (`served`, `model.hosted.private_served`, ADR-1907);
  the sealed use must still allow it.
- `file` (`subscription`): no token file is read at the relay (ADR-538 section 2: the operator's token files are
  replaced by further subscriptions with `use: pool`, which the central executor writes from the operator's central
  secrets, `relay.secrets`, and the hub orders as `shared`): refused `missing`, and the hub decides again.
- `platform`: the platform key from the operator's central secret (`platform_key`, `relay.secrets`), never a file.
- ADR-1027 (`program_families.KINDS`): `own` `api_key` of the family `google` - the owner's record sealed only to the
  central executors (`central_models.records`), its provider's base as the upstream.
- Upstreams: `MODEL_UPSTREAM_ANTHROPIC`, `MODEL_UPSTREAM_OPENROUTER` (settings of this executor), the second
  program's two injections (`program_families.OWN_UPSTREAMS`: the direct path's fixed base of each access kind,
  `model.access.upstream_of`), and the relay-only family's API-key base of `program_families.upstream`.

Every failure is a reason of `access_refused` (`model.orders`): `missing`, `unreadable`, `record_invalid`,
`sealed_use`, `token_expired`, `order_invalid`. Nothing here chooses another access.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from agent_runner.credentials import cache, subscriptions
from agent_runner.model import orders, provision
from agent_runner.model.access import upstream_anthropic, upstream_of
from agent_runner.orgs.db import session as store_session
from agent_runner.relay import book as books
from agent_runner.relay import families, program_families

DEFAULT_UPSTREAM_OPENROUTER = "https://openrouter.ai/api"


def _expired(value: object, now: datetime) -> bool:
    if not isinstance(value, str):
        return False
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return True
    return moment <= now


class ExecutorResolver:
    """The `loop.Resolver` of a central executor (module docstring)."""

    def __init__(
        self,
        context: Any,
        *,
        platform_key: Callable[[], str | None],
        sealed: Callable[[str, object, str], bool],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        served: Callable[[str, str], frozenset[str]] = lambda _org, _owner: frozenset(),
    ) -> None:
        self.context = context
        self.platform_key = platform_key
        self.sealed = sealed
        """`(owner, use, org_id)` -> the sealed use allows the organization (`model.operator.sealed_use_allows`)."""
        self.now = now
        self.served = served
        """`(org_id, owner_id)` of a session -> the organizations it may be served for besides its own
        (`model.hosted.private_served`, ADR-1907: an admin's private organization while the hub's switch is on); none
        by default."""

    def upstream(self, injection: families.Injection) -> str | None:
        config = getattr(self.context, "config", None)
        if injection.upstream == "MODEL_UPSTREAM_ANTHROPIC":
            return upstream_anthropic(self.context)
        if injection.upstream == "MODEL_UPSTREAM_OPENROUTER":
            value = getattr(config, "model_upstream_openrouter", None)
            return value if isinstance(value, str) else DEFAULT_UPSTREAM_OPENROUTER
        kind = program_families.OWN_UPSTREAMS.get(injection.upstream)
        if kind is not None:
            # the second program's own records: the base its direct path uses for the kind (`program_families`)
            return upstream_of(self.context, provision.OPENAI, kind).rstrip("/")
        # the families of ADR-1027 (`program_families`): the provider's base, else None
        return program_families.upstream(self.context, injection.upstream)

    async def secret(self, listed: books.Listed, injection: families.Injection) -> families.Secret | str:
        access = listed.access or {}
        source = access.get("source")
        if injection.credential_kind == "platform_model_key":
            key = self.platform_key()
            return orders.UNREADABLE if key is None else families.Secret(key)
        if injection.credential_kind in program_families.KINDS:
            return await self._central(listed, injection, source)
        if source == "own":
            return await self._own(listed.owner_id, injection.credential_kind)
        if source == "shared" and injection.credential_kind == "claude_subscription":
            record = access.get("subscription_id")
            return await self._shared(str(record), listed) if isinstance(record, str) else orders.ORDER_INVALID
        if source == "file" and injection.credential_kind == "claude_subscription":
            return orders.ABSENT
        return orders.ORDER_INVALID

    async def _central(
        self, listed: books.Listed, injection: families.Injection, source: object
    ) -> families.Secret | str:
        """ADR-1027: the owner's record sealed only to the central executors (`program_families.secret`), never the
        runner's credential cache; only an `own` order names it."""
        if source != "own":
            return orders.ORDER_INVALID
        found = await program_families.secret(self.context, listed.owner_id, injection.credential_kind)
        return found if isinstance(found, str) else families.Secret(*found)

    async def _own(self, owner: str, kind: str) -> families.Secret | str:
        """The owner's own record of `kind` under `CK` - the first program's and the second program's (module
        docstring): the same opening, the same refusals."""
        try:
            async with cache.opened(self.context, owner, kind) as body:
                if provision.further(kind, body):
                    return orders.ABSENT
                secret = provision.owner_secret(kind, body)
                account = provision.owner_account(kind, body)
        except cache.CredentialUnavailable as exc:
            return orders.ABSENT if exc.reason == "missing" else orders.UNREADABLE
        if secret is None:
            return orders.UNREADABLE
        fields = {"owner_id": owner} if account is None else {"owner_id": owner, provision.ACCOUNT_FIELD: account}
        return families.Secret(secret, fields)

    async def _record(self, record_id: str) -> subscriptions.Subscription | str:
        """The further subscription `record_id`, cached or fetched; the reason when there is none to open."""
        async with store_session(self.context.pool) as conn:
            found = await subscriptions.cached(conn, record_id)
        try:
            if found is None:
                found = await subscriptions.fetch(self.context, record_id)
        except Exception:
            return orders.UNREADABLE
        return orders.ABSENT if found is None or found.primary else found

    async def _shared(self, record_id: str, listed: books.Listed) -> families.Secret | str:
        found = await self._record(record_id)
        if isinstance(found, str):
            return found
        try:
            async with subscriptions.opened(self.context, found) as body:
                token, use, expires = body.get("token"), body.get("use"), body.get("expires_at")
        except cache.CredentialUnavailable:
            return orders.RECORD_INVALID
        # the session's organization, and for an admin's private organization those its owner is an active admin of
        # by this executor's verified logs (ADR-1907): the sealed use must allow one of them
        orgs = sorted({listed.org_id, *self.served(listed.org_id, listed.owner_id)})
        reason = None
        if not isinstance(token, str) or not token:
            reason = orders.RECORD_INVALID
        elif not any(self.sealed(found.owner, use, org) for org in orgs):
            reason = orders.SEALED_USE
        elif _expired(expires, self.now()):
            reason = orders.TOKEN_EXPIRED
        return families.Secret(str(token), {"owner_id": found.owner}) if reason is None else reason
