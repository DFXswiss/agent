"""How the central executor opens the credential of a session's access order for the relay (ADR-538 section 3a,
"Access kinds and credentials"; ADR-818 section 5: the check of the order, executed at the relay).

- `own` (`subscription`, `api_key`): the owner's record of the injection's kind through the executor's credential cache
  (`credentials.cache.opened_copy`, the platform key of ADR-470 section 3), and only when its sealed use names the owner
  or it needs none (`operator.serves_owner`, the check of the direct path too; else `sealed_use`). The same for the
  second agent program's family `openai` (owner decision of 2026-12-14, ADR-538 section 3 as amended): its own records
  `openai_api_key` and `openai_subscription` are the owner's under `CK` and open on this path exactly as the
  first program's, the subscription with the login's account (`provision.owner_account`,
  which its injection sends as `chatgpt-account-id`; a login without it does not open); its organization's subscription
  comes as `shared` (below).
- `shared` (`subscription`) of the second program's family (ADR-1882 as amended on 2026-12-21, like the organization's
  first-program subscriptions): the organization's `openai_subscription` record `subscription_id`, its primary or a
  further one, opened by that ID through the executor's credential cache with the organization's credential key
  (`credentials.program_records`) - only while this executor holds that key -, else
  `unreadable`; never another record and never the
  owner's own. For a session of an admin's private organization while the hub's switch `admin_private_accesses` is on,
  the record of an organization its owner is an active admin of by this executor's verified logs (`served`,
  `model.hosted.private_served`, ADR-1907) serves as well, opened the same way with that organization's credential key
  and only when its cached record is the ordered one. The executor's cache of the records follows the organization's
  change notice and list like that of every device that holds the organization's key
  (`credentials.program_records.reread`, `reread_regularly`; ADR-1882 as amended on 2026-12-23 and 2026-12-24). Its
  sealed use must allow the organization too, and a record without one does (`sealed_use`). A person's record of the
  family that is released for the organization serves by the rule of the first program below (`_of_person`, `_shared`;
  amendment of 2026-12-27).
- `shared` (`subscription`) of the first program: the further subscription `subscription_id`, fetched and verified
  (`credentials.subscriptions`), its token current (`expires_at`), and its **sealed** use allowing the session's
  organization by the one rule of the runner (`model.operator.sealed_use_allows`: `orgs` names it, or `pool` while
  the record's owner holds the role `operator` and the platform log grants the organization the operator's
  subscriptions; from the verified platform state, no token directory): else `sealed_use`. For a session of an
  admin's private organization while the hub's switch `admin_private_accesses` is on, an organization its owner is an
  active admin of by this executor's verified logs counts as well (`served`, `model.hosted.private_served`, ADR-1907);
  the sealed use must still allow it. A use that names the owner of the record serves the sessions of that person as
  well, in whatever organization (`model.operator.own`, ADR-1882, "Built: the own sessions as a use").
- `file` (`subscription`): no token file is read at the relay (ADR-538 section 2: a token file is no subscription
  any more; further subscriptions with `use: pool` replaced them, which the central executor writes from the operator's
  central secrets, `relay.secrets`, and the hub orders as `shared`): refused `missing`, and the hub decides again.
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

from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.model import operator, orders, provision
from agent_runner.model.access import upstream_anthropic, upstream_of
from agent_runner.orgs.db import session as store_session
from agent_runner.relay import book as books
from agent_runner.relay import families, program_families

DEFAULT_UPSTREAM_OPENROUTER = "https://openrouter.ai/api"
ORG_KIND = "openai_subscription"
"""The second program's subscription kind, of which an organization holds one or several records (ADR-1882 as
amended)."""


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
        if source == "shared" and injection.credential_kind in ("claude_subscription", ORG_KIND):
            return await self._ordered_shared(listed, injection.credential_kind)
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
        docstring): the same opening, the same check of the sealed use, the same refusals."""
        try:
            # the very record the body was opened from: the relay names it with the answers it serves
            async with cache.opened_copy(self.context, owner, kind) as (record, body):
                if not operator.serves_owner(owner, kind, body):
                    return orders.SEALED_USE
                secret = provision.owner_secret(kind, body)
                account = provision.owner_account(kind, body)
                fields = {"owner_id": owner, "record_id": str(record["header"]["id"])}
        except cache.CredentialUnavailable as exc:
            return orders.ABSENT if exc.reason == "missing" else orders.UNREADABLE
        if secret is None:
            return orders.UNREADABLE
        if account is not None:
            fields[provision.ACCOUNT_FIELD] = account
        return families.Secret(secret, fields, record)

    async def _ordered_shared(self, listed: books.Listed, kind: str) -> families.Secret | str:
        """An order `shared` (module docstring): the organization's subscription of the second program for its kind,
        else a further subscription of the first program; without the record's ID `order_invalid`."""
        record = (listed.access or {}).get("subscription_id")
        if not isinstance(record, str):
            return orders.ORDER_INVALID
        if kind == ORG_KIND and not await self._of_person(listed, record, kind):
            found = await self._organization(listed.org_id, record, kind)
            if not isinstance(found, str):
                return found
            # for an admin's private organization the record of an organization its owner is an active admin of by
            # this executor's verified logs (ADR-1907, `served`), opened with that organization's credential key and
            # only when its cached record is exactly the ordered one; the session's own organization comes first, and
            # nothing else is asked once it serves
            for org in sorted(self.served(listed.org_id, listed.owner_id)):
                other = await self._organization(org, record, kind)
                if not isinstance(other, str):
                    return other
            # read by its ID meanwhile (`program_records.opened`): a person's released record goes on below
            if not await self._of_person(listed, record, kind):
                return found
        return await self._shared(record, listed, kind)

    async def _of_person(self, listed: books.Listed, record_id: str, kind: str) -> bool:
        """This executor caches the record of the second program for an owner that is none of the organizations the
        session may be served for: a person who released it (module docstring)."""
        async with store_session(self.context.pool) as conn:
            found = await subscriptions.cached(conn, record_id, kind)
        return found is not None and found.owner not in {
            listed.org_id,
            *self.served(listed.org_id, listed.owner_id),
        }

    async def _organization(self, org: str, record_id: str, kind: str) -> families.Secret | str:
        """The organization's subscription of the second program (module docstring, ADR-1882 as amended on
        2026-12-21 and 2026-12-24): its `openai_subscription` record `record_id`, opened by that ID with the
        organization's credential key only when this executor holds it and only while its sealed use allows the
        organization (`sealed_use`; a record without a use allows it); anything else is `unreadable` - never another
        record, never the owner's own."""
        try:
            async with program_records.opened(self.context, org, kind, record_id) as (_header, body):
                # a login without its account carries no secret (`provision.owner_secret`): its injection needs both
                secret = provision.owner_secret(kind, body)
                account = provision.owner_account(kind, body)
                allowed = self.sealed(org, body.get("use"), org)
        except cache.CredentialUnavailable:
            return orders.UNREADABLE
        if not allowed:
            return orders.SEALED_USE
        if secret is None:
            return orders.UNREADABLE
        return families.Secret(secret, {"owner_id": org, provision.ACCOUNT_FIELD: account})

    async def _record(self, record_id: str, kind: str) -> subscriptions.Subscription | str:
        """The further subscription `record_id` of `kind`, cached or fetched, never a login this executor knows a newer
        one of (`subscriptions.present`); the reason when there is none to open."""
        try:
            found = await subscriptions.present(self.context, record_id, kind)
        except Exception:
            return orders.UNREADABLE
        return orders.ABSENT if found is None or found.primary else found

    async def _shared(self, record_id: str, listed: books.Listed, kind: str) -> families.Secret | str:
        """A further subscription of either program by the runner's one rule of the sealed use."""
        found = await self._record(record_id, kind)
        if isinstance(found, str):
            return found
        try:
            async with subscriptions.opened(self.context, found, serving=True) as body:
                # `owner_secret` also refuses a login of the second program without its account, which cannot be sent
                token = provision.owner_secret(kind, body) if kind == ORG_KIND else body.get("token")
                use, expires = body.get("use"), body.get("expires_at")
                account = provision.owner_account(kind, body)
        except cache.CredentialUnavailable:
            return orders.RECORD_INVALID
        # the session's organization, and for an admin's private organization those its owner is an active admin of
        # by this executor's verified logs (ADR-1907), and its owner's own sessions: the sealed use must allow one
        orgs = sorted({listed.org_id, *self.served(listed.org_id, listed.owner_id), operator.own(listed.owner_id)})
        reason = None
        if not isinstance(token, str) or not token:
            reason = orders.RECORD_INVALID
        elif not any(self.sealed(found.owner, use, org) for org in orgs):
            reason = orders.SEALED_USE
        elif _expired(expires, self.now()):
            reason = orders.TOKEN_EXPIRED
        if reason is not None:
            return reason
        fields = {"owner_id": found.owner}
        if account is not None:
            fields[provision.ACCOUNT_FIELD] = account
        own = self.sealed(found.owner, use, operator.own(listed.owner_id))
        return families.Secret(str(token), fields, found.record, own)
