"""The building blocks of a session's model access: the owner's credential opened, the provisioning body and what was
provisioned (05-runner.md sections 6.1 step 3, 10.1-10.3, 2.6; 03-api.md section 7.1; ADR-010, ADR-026, ADR-052;
KONZEPT E-73, ADR-818).

**The hub decides** which model access a session runs on and sends it as the session's access order
(`model.orders`). This device carries the order out (`model.ordered`: `resolve` for a start or resume, `outcome` for
what the order says now) and chooses nothing: this module holds no walk over the access kinds, no order between them,
no crossing rule, no estimate and no fallback - they were here until ADR-818 and are the hub's now
(`agent_hub.models.access`). A session without an order gets no model access (`model.orders.MISSING`,
`access_order_missing`).

What `model.ordered` and the renewal (`model.gateways`) build an ordered access from:

- `owner_status(env, owner, credential_kind)`: the owner's `claude_subscription` / `anthropic_api_key` credential as
  it opens on this device (`credentials.cache.opened`: cached record, else fetched on demand; verified, decrypted for
  this call only) - `MISSING` without such a record, `UNUSABLE` for a record this device cannot open (no `CK`), a
  malformed body or a hub/transport failure while fetching. An own `claude_subscription` record with the body of a
  further subscription (measured only, or shared) is no own access: it counts as missing, not as unusable;
- `on_entry(env, desired, base, name, held)`: the provisioning of a subscription of the organization - a token file
  of the operator or a further subscription (`model.operator`, KOR-23, ADR-052). It is reported as `subscription`
  like the owner's own; the session is bound to the entry (`operator.bind`) and the stamp carries the entry's name
  and identity, so the renewal follows the file;
- `platform_body(env, org_id, key)`: the provisioning of DFX access with the organization's daily platform budget
  (`platform_budget` of `GET /v1/device/state`, plus what the hub has not counted yet);
- `serves(env, desired, step)`: the catalog of an access kind allows the session's required model
  (`Desired.model_required`, ADR-641 section 2) - a required model is never replaced by another one;
- `logs_read(env, desired)` and `logs_permitted(kind, family)`: **production logs stay with the permitted provider
  families** (ADR-775 section 3 as amended on 2026-12-23, `provision.LOG_PROVIDERS`): an access kind of the first
  program's family `claude` or of the second program's family `openai` (the two are
  treated alike); DFX access and every other or unknown family are outside (fail closed). The hub leaves an
  access outside them out of its decision once the task has read production logs (`agent_hub.models.access`); the
  runner's check of a start or resume on an ordered access outside them (`model.ordered.outside`: DFX access, and an
  access of a family without a direct path, on the direct path and in the relay form) refuses it as well when the
  task read them - by the hub's mark or a query on this device - or when the hub refuses its claim
  (`model.ordered`, `loki.claims`), and an unanswered claim ends the try with `ClaimUnanswered`: the start or resume
  is tried again (`CLAIM_UNANSWERED`), never moved outside on a guess.

The result of a start or resume is a `Resolved`: the `Choice` (kind, model, model environment of 05 section 10.3) and
the body of `PUT .../credential` (`model.provision`), which holds the secret: it is handed to the guest and dropped,
never logged or stored. What was provisioned (kind, owner, record version, budget, a digest of the platform key -
never the key) is remembered per daemon (`Provisions`) so the renewal of `model.gateways` sees changes. The access
label and the access key of a session's access are kept with the session (`runner.session.model_label`, `model_key`,
`stored_access`), so a pause, a restart of the daemon and the usage report know what the session runs on.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Iterator, Mapping
from contextlib import AbstractAsyncContextManager, contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, cast

from agent_runner.config import PROGRAM_API_UPSTREAM, PROGRAM_SUBSCRIPTION_UPSTREAM
from agent_runner.credentials import cache, own_order, program_records
from agent_runner.errors import RunnerError
from agent_runner.loki import reads as log_reads
from agent_runner.model import limits, operator, policy, provision, selection, uncounted
from agent_runner.model.selection import Choice
from agent_runner.orgs.db import session as store_session
from agent_runner.sessions import records
from agent_runner.sessions.desired import Desired

UNAVAILABLE = "model_access_unavailable"
QUOTA = "model_quota_exhausted"
UNKNOWN_VERSION = -1
"""Stamp version when the record changed while it was opened: the next renewal provisions again."""
BUDGET = "budget_exceeded"
DEFAULT_UPSTREAM_ANTHROPIC = "https://api.anthropic.com"
ATTRIBUTE = "model_provisions"
OPERATOR = "operator"
"""The access label of a subscription of the organization (reported as the access kind `subscription`)."""
CLAUDE, OPENROUTER = "claude", "openrouter"
FAMILY_OF = {"subscription": CLAUDE, "api_key": CLAUDE, OPERATOR: CLAUDE, "platform": OPENROUTER}
"""The provider family of each label and access kind (ADR-791): the owner's subscription and API key and the
organization's subscriptions are `claude`, DFX access over OpenRouter (`platform`) is `openrouter`."""
KINDS_OF = {CLAUDE: ("subscription", "api_key"), OPENROUTER: ("platform",)}
"""The catalog access kinds of each family."""
NOT_ALLOWED = "model_not_allowed"
"""The failure reason of a session whose model its access does not serve: a binding whose model its family does not
serve (a session served across families before ADR-791), or a provider refusal of a model of another family."""
BINDING_SQL = "SELECT bound_family, bound_model_id FROM runner.session WHERE id = %s"


def family_serves(catalog: Any, family: str, model: str | None) -> bool:
    """`model` is one the catalog allows for an access kind of `family` (None: the family's default, always)."""
    return model is None or any(model in catalog.policy(kind).allowed for kind in KINDS_OF[family])


def foreign(catalog: Any, family: str, model: object) -> bool:
    """`model` is a model of another family than `family`: the catalog allows it only for access kinds of others."""
    if not isinstance(model, str) or family_serves(catalog, family, model):
        return False
    return any(family_serves(catalog, other, model) for other in KINDS_OF if other != family)


async def binding(env: Any, desired: Desired) -> tuple[str | None, str | None]:
    """`(family, model)` the session is bound to (ADR-791): what this device stored of it
    (`runner.session.bound_family`/`bound_model_id`), else the hub's binding (`Desired.bound_family`, also that of a
    session it continues on this device after a failure elsewhere); `(None, None)` while it is not bound."""
    if env.context is not None:
        async with store_session(env.context.pool) as conn:
            row = await (await conn.execute(BINDING_SQL, (desired.session_id,))).fetchone()
        if row is not None and row[0] is not None:
            return row[0], row[1]
    return desired.bound_family, desired.bound_model_id


def logs_permitted(kind: str, family: str | None) -> bool:
    """The access kind (or label) `kind` of the provider family `family` may run once the task has read production
    logs (module docstring): a family of `provision.LOG_PROVIDERS` and one of its own kinds of
    `provision.CREDENTIAL_KINDS` (`loki.access.PERMITTED_ACCESS`); the organization's subscriptions are reported as
    `subscription`. Every family has kinds of the same names, so the family decides first; DFX access (`platform`) and
    an unknown family (None) are never permitted (fail closed)."""
    if family not in provision.LOG_PROVIDERS:
        return False
    return ("subscription" if kind == OPERATOR else kind) in provision.CREDENTIAL_KINDS[family]


async def logs_read(env: Any, desired: Desired) -> bool:
    """The session's task has read production logs (ADR-775 section 3): the hub marks it in the desired state
    (`policy.logs_read`, from its record of the log queries: it survives the task's close, the wipe of a closed task
    and a move to another device), or a `loki.query` of the task executes or succeeded on this device
    (`loki.reads.task_read`: the mark before the hub has sent its next desired state); without a daemon context only
    the hub's mark is known. The hub orders no access outside the permitted provider families for such a task; the
    runner's check of an order reads this as well (`model.ordered`)."""
    if policy.logs_read(env.desired, desired.task_id):
        return True
    if env.context is None:
        return False
    async with store_session(env.context.pool) as conn:
        return await log_reads.task_read(conn, desired.task_id)


class AccessRefused(Exception):
    """No model access for the session: `reason` is a session failure reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ClaimUnanswered(AccessRefused):
    """The hub did not answer the claim of a start outside the permitted provider families (`loki.claims`, ADR-775
    section 3): a start or
    resume tries again (`CLAIM_UNANSWERED`); every other caller sees no access (`UNAVAILABLE`)."""

    def __init__(self) -> None:
        super().__init__(UNAVAILABLE)


CLAIM_UNANSWERED = "claim_unanswered"
"""The internal reason of a start or resume whose claim the hub did not answer: retried, never reported; the session
fails `UNAVAILABLE` only once its attempts are used up."""


@dataclass(frozen=True)
class Stamp:
    """What a provisioning was built from (no secret): compared by the refresh."""

    access: str
    owner_id: str
    version: int | None = None
    key_digest: str | None = None
    budget: tuple[float, float] | None = None
    operator: tuple[str, operator.Identity] | None = None
    """Name and identity of the operator's token file the provisioning was built from (KOR-23)."""
    grant: str | None = None
    """The session grant of the central model relay the provisioning carried (ADR-538 section 3a, `model.relay`): a
    provisioning in the relay form holds no secret and is renewed when the hub lists another grant."""
    record: str | None = None
    """The ID of the record a direct subscription of either program, or an API key of a further program's family, was
    opened from (`ordered._own`, `ordered._program_own`, `ordered._program_org`, `model.gateways._opened_target`): two
    records of one owner and version are two provisionings (ADR-1882 amendment). None for every other access."""
    opened: str | None = field(default=None, compare=False)
    """The ID of the owner's own first-program API key the provisioning was opened from (`ordered._own`,
    `cache.opened_header`), read only by `record_present`: a resume delivers it only while this very record is cached,
    never a record of the same kind cached after its purge (Review 2 of #2365). Neither compared by the refresh nor part
    of the holder (`holder_of`)."""


@dataclass
class Provisions:
    """Session ID -> `Stamp` of its last provisioning, per daemon."""

    stamps: dict[str, Stamp] = field(default_factory=dict)
    """The installed provisionings: a stamp is here only once the session's guest confirmed its delivery."""
    proposed: dict[str, Stamp] = field(default_factory=dict)
    """The provisionings a start or resume resolved (`model.ordered._resolved`) and has not delivered yet: published to
    `stamps` only once the guest confirmed the delivery (`sessions.start.Starter._provision`), dropped on every other
    outcome. No renewal, purge or reprovisioning reads them as installed."""
    subscribed: bool = False
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    """One lock per session: renewal and withdrawal of a session never interleave (`model.gateways`)."""
    withdrawn: set[str] = field(default_factory=set)
    refused: set[str] = field(default_factory=set)
    """Sessions whose gateway refused a model of another provider family (`model.usage`, ADR-791 section 5): the
    renewal ends them with `model_not_allowed` (`model.gateways.misbound`)."""
    put_refused: set[str] = field(default_factory=set)
    """Sessions whose guest explicitly refused the last credential put to it (`model.gateways.put`, `GuestRefused`):
    it provably did not take it - unlike a put without an answer (unreachable, a timeout), which it may have taken."""
    later: set[asyncio.Task[None]] = field(default_factory=set)
    """The purges of other sessions a purge listener left to tasks of their own (`model.gateways.on_purge` inside a
    renewal never takes another session's lock), kept until each has taken its session's lock and decided."""
    purges: dict[str, set[tuple[str, str, str, str | None]]] = field(default_factory=dict)
    """Session ID -> the purges `(owner, family, credential kind, record)` whose task (`later`) failed before it decided
    the session - `record` the purged record, or without its ID the one the installed stamp named when the purge was
    left (`Stamp.record`), None when none was named: the cache deleted the record already, so no second purge calls the
    listener again; the next renewal of all sessions decides each under the session's lock
    (`model.gateways.retry_purges`) and drops it once decided."""
    transitions: dict[str, tuple[str, str, bool]] = field(default_factory=dict)
    """Session ID -> `(access kind, cause, delivered)` of a withdrawal whose guest part went through
    (`model.gateways._withdraw`: the withdrawn credential put, its holder kept) but whose session transition - the
    pause or the failure - did not (a store error): the next renewal of all sessions finishes it
    (`model.gateways.finish_withdrawal`), also when the gateway holds nothing any more."""

    def lock(self, session_id: str) -> asyncio.Lock:
        return self.locks.setdefault(session_id, asyncio.Lock())


def provisions(context: Any) -> Provisions:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Provisions):
        return found
    created = Provisions()
    setattr(context, ATTRIBUTE, created)
    return created


@contextmanager
def attempt(context: Any, session_id: str) -> Iterator[None]:
    """One attempt of a start or resume, from the resolution of its access - `model.ordered._resolved` proposes its
    stamp (`Provisions.proposed`) - through its delivery (`sessions.start.Starter._provision`, which takes it): on
    every exit of the attempt - a delivery, a failure before or after the guest session was created, a retry of the
    steps, a cancellation - no proposal of the session is left, so none outlives the attempt that made it and none is
    read by a later attempt or kept by the renewal for a session that stays `resuming` (Review 2 of #2349, finding 4).
    Without a daemon context nothing is proposed."""
    try:
        yield
    finally:
        if context is not None:
            provisions(context).proposed.pop(session_id, None)


@dataclass(frozen=True)
class Wait:
    """The order of the session waits (ADR-081 section 3, ADR-818 section 5): `until` is the end the hub names and
    `choice` its `dfx_choice` - a DFX access would be available but the crossing rule bars it."""

    until: float
    choice: bool


@dataclass(frozen=True)
class Resolved:
    choice: Choice
    credential: dict[str, Any]
    stamp: Stamp
    label: str = ""
    """`subscription`, `api_key` (the owner's own), `operator` (a subscription of the organization) or `platform`."""
    key: str | None = None
    """The access key of the access (`model.limits`), None for one without a key."""
    wait: Wait | None = None
    """Set when the session starts on the ordered access and waits (ADR-081 section 3)."""

    def __repr__(self) -> str:
        return f"Resolved(access={self.choice.access!r}, model_id={self.choice.model_id!r}, credential=<redacted>)"


def upstream_anthropic(context: Any) -> str:
    """`AGENT_RUNNER_MODEL_UPSTREAM_ANTHROPIC` of the daemon configuration."""
    config = getattr(context, "config", None)
    value = getattr(config, "model_upstream_anthropic", None)
    return value if isinstance(value, str) else DEFAULT_UPSTREAM_ANTHROPIC


UPSTREAMS = {
    (provision.OPENAI, "api_key"): PROGRAM_API_UPSTREAM,
    (provision.OPENAI, "subscription"): PROGRAM_SUBSCRIPTION_UPSTREAM,
}
"""`(family, access kind)` -> the upstream of the second program's own access: fixed in the code, no device setting
(`config.PROGRAM_API_UPSTREAM`, `config.PROGRAM_SUBSCRIPTION_UPSTREAM`); a test points it at a double by patching
this table."""


def upstream_of(context: Any, family: str, kind: str) -> str:
    """The upstream of an owner's own access of `family`: `MODEL_UPSTREAM_ANTHROPIC` for the first program, the fixed
    base of `UPSTREAMS` for the second (`model.provision`)."""
    if family == provision.CLAUDE:
        return upstream_anthropic(context)
    return UPSTREAMS[(family, kind)]


def key_digest(key: str) -> str:
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def budget_stamp(budget: Mapping[str, Any] | None) -> tuple[float, float] | None:
    """What a renewal compares: the limit and the amount (`journal_through` alone does not renew)."""
    return None if budget is None else (budget["usd_per_day"], budget["spent_usd"])


def _line(env: Any, text: str) -> None:
    env.log(f"runner.model {text}")


MISSING = "missing"
UNUSABLE = "unusable"


async def owner_secret(env: Any, owner: str, credential_kind: str) -> tuple[str, int] | None:
    """`(secret, record version)` of the owner's credential when it opens on this device, else None (`owner_status`)."""
    found = await owner_status(env, owner, credential_kind)
    return None if isinstance(found, str) else found


def own_body(env: Any, desired: Desired, kind: str, opened: Opened, family: str | None = None) -> dict[str, Any]:
    """The provisioning of the owner's own record of the access kind `kind` for the session's program family
    (`provision.owner_credential`): the first program's catalog and `MODEL_UPSTREAM_ANTHROPIC`, or for the second
    program its family's upstream and the hub's model allow-list (`Desired.program`). `family`: the family the caller
    knows (the program this device provisioned the session for), else the entry's."""
    if family is None:
        family = provision.family_of(desired.agent_program) or provision.CLAUDE
    program = desired.program
    return provision.owner_credential(
        kind=kind,
        secret=opened.secret,
        upstream=upstream_of(env.context, family, kind),
        catalog=env.catalog,
        family=family,
        models=None if program is None else list(program.models()),
        account=opened.account,
    )


async def owner_status(env: Any, owner: str, credential_kind: str) -> tuple[str, int] | str:
    """`(secret, record version)` of the owner's credential when it opens on this device, `MISSING` when the owner has
    no such record, when its body does not serve the owner's own sessions (`provision.further`) or when there is no
    daemon context to ask, else `UNUSABLE` (no `CK`, another malformed body, the hub or the transport failed while
    fetching). The version is the cached one before and after opening; when they differ (a new version arrived
    meanwhile) it is `UNKNOWN_VERSION`, so the stamp never claims a version the gateway does not hold."""
    found = await owner_opened(env, owner, credential_kind)
    return found if isinstance(found, str) else (found.secret, found.version)


@dataclass(frozen=True, repr=False)
class Opened:
    """An owner's credential as it opened on this device: the secret, the record version (`owner_status`), for an
    `openai_subscription` the login's account (`provision.owner_account`), the ID of the record it opened from for a
    kind of `by_record` (`record`, the stamp's) and for every kind (`source`, `cache.opened_header`)."""

    secret: str
    version: int
    account: str | None = None
    record: str | None = None
    source: str | None = None

    def __repr__(self) -> str:
        return f"Opened(version={self.version!r}, secret=<redacted>)"


async def owner_opened(env: Any, owner: str, credential_kind: str, record: str | None = None) -> Opened | str:
    """`owner_status` with the account of an `openai_subscription` (`Opened`). `record`: exactly that subscription of
    the owner, the one an order names; None: the one the forms without an ID mean (`own_order`), and every other
    kind."""
    if env.context is None:
        return MISSING
    return await _opened(env, owner, credential_kind, record)


def by_record(credential_kind: str) -> bool:
    """A subscription of either program, or an API key of a further program's family: its provisioning's stamp names
    the record (`Stamp.record`), so its ID and version are those of the very record the secret opened from."""
    found = provision.family_of_kind(credential_kind)
    return credential_kind in own_order.KINDS or (found is not None and found[0] != provision.CLAUDE)


def _read(
    context: Any, owner: str, credential_kind: str, record: str | None
) -> AbstractAsyncContextManager[tuple[dict[str, Any], dict[str, Any]]]:
    """`(header, body)` of the owner's record `record`, or of the one the forms without an ID mean."""
    if record is None:
        return cache.opened_header(context, owner, credential_kind)
    return program_records.opened(context, owner, credential_kind, record)


async def _opened(env: Any, owner: str, credential_kind: str, named: str | None) -> Opened | str:
    context = env.context
    record: str | None = None
    try:
        if by_record(credential_kind):
            # the header of the very record the body was opened from (`cache.opened_header`, as
            # `ordered._program_org`): a fetch that replaces the cached record meanwhile never lends its ID or version
            async with _read(context, owner, credential_kind, named) as (header, body):
                further = provision.further(credential_kind, body)
                secret = provision.owner_secret(credential_kind, body)
                account = provision.owner_account(credential_kind, body)
                record, version = str(header["id"]), int(header["version"])
                source = record
        else:
            async with store_session(context.pool) as conn:
                before = await cache.cached(conn, owner, credential_kind)
            # the ID of the very record the body was opened from (`cache.opened_header`), kept apart from the version
            async with cache.opened_header(context, owner, credential_kind) as (header, body):
                further = provision.further(credential_kind, body)
                secret = provision.owner_secret(credential_kind, body)
                account = provision.owner_account(credential_kind, body)
                source = str(header["id"])
            async with store_session(context.pool) as conn:
                found = await cache.cached(conn, owner, credential_kind)
            # the cached version before and after the opening: a new version stored meanwhile is no known version
            same = found is not None and (before is None or before[0] == found[0])
            version = found[0] if same and found is not None else UNKNOWN_VERSION
    except cache.CredentialUnavailable as exc:
        if exc.reason == "missing":
            return MISSING
        _line(env, f"credential_unusable owner={owner} kind={credential_kind} reason={exc.reason}")
        return UNUSABLE
    except Exception as exc:
        # hub refusal or transport error while fetching on demand: unavailable for this start
        _line(env, f"credential_fetch_failed owner={owner} kind={credential_kind} error={type(exc).__name__}")
        return UNUSABLE
    if secret is None:
        # a subscription its owner only measures or shares with organizations never serves the owner's own sessions:
        # it is no own subscription at all, not an unusable one
        if not further:
            _line(env, f"credential_unusable owner={owner} kind={credential_kind} reason=body")
        return MISSING if further else UNUSABLE
    return Opened(secret, version, account, record, source)


def record_of(found: tuple[int, dict[str, Any]] | None) -> str | None:
    """The ID of a cached record (`cache.cached`), None without one."""
    header = None if found is None else found[1].get("header")
    return str(header["id"]) if isinstance(header, dict) and header.get("id") is not None else None


def _select(env: Any, request: selection.Request) -> Choice | None:
    try:
        return selection.select(request, catalog=env.catalog, strategies=env.strategies)
    except RunnerError:
        return None


async def platform_body(
    env: Any, org_id: str, key: str | None, vm_id: str | None = None
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The platform provisioning with the budget of the organization: the hub's amount plus what it has not counted
    yet, and the journal position of the session's VM (`model.uncounted`, KOR-10). Without a key (`None`, the relay
    form of ADR-538 section 3a) only its policy fields - no upstream and no secret."""
    desired = env.desired  # one snapshot: the reconcile step may replace it while the store is read
    budget = await uncounted.budget(env, desired, provision.platform_budget(desired, org_id), org_id, vm_id)
    if key is None:
        policy = {"access": "platform", "models_allowed": provision.models_of(env.catalog, "platform")}
        return {**policy, **provision.platform_policy(env.catalog, budget)}, budget
    body = provision.platform_credential(key=key, upstream=env.upstream_openrouter, catalog=env.catalog, budget=budget)
    return body, budget


async def on_entry(
    env: Any, desired: Desired, base: selection.Request, name: str, held: tuple[str, operator.Identity]
) -> Resolved:
    """The provisioning of the session from the entry `name` of the organization's subscriptions, whose current token
    and identity are `held` (module docstring); the session is bound to the entry."""
    token, identity = held
    choice = _select(env, replace(base, preference="subscription", credentials=frozenset({"subscription"})))
    assert choice is not None  # the owner's subscription strategy always serves a credential it is given
    body = provision.owner_credential(
        kind="subscription", secret=token, upstream=upstream_anthropic(env.context), catalog=env.catalog
    )
    pool = operator.pool_for(env.context)
    assert pool is not None  # the entry was read from it
    await operator.bind(env.context, pool, desired.session_id, name)
    _line(env, f"operator_subscription session_id={desired.session_id} file={name}")
    stamp = Stamp(access="subscription", owner_id=desired.owner_id, operator=(name, identity))
    return Resolved(choice=choice, credential=body, stamp=stamp, label=OPERATOR, key=limits.operator_key(name))


def dfx_key(env: Any) -> str | None:
    """The access key of DFX access on this device: the limited DFX key of an org device, None on a platform device."""
    return limits.dfx_key(env.device_id) if env.device_kind == "org" else None


def serves(env: Any, desired: Desired, step: str) -> bool:
    """The access kind `step` may run the session's model: never when the kind is of another provider family than the
    one the session is bound to (`Desired.bound_family`, ADR-791); else always, unless the model is required
    (`Desired.model_required`) and the catalog does not allow it for that kind."""
    if desired.bound_family is not None and FAMILY_OF[step] != desired.bound_family:
        return False
    if not desired.model_required:
        return True
    return desired.model_id_pref in env.catalog.policy(step).allowed


LABEL_SQL = "SELECT model_label, model_key FROM runner.session WHERE id = %s"


async def remember(
    env: Any,
    session_id: str,
    label: str,
    key: str | None,
    bound: tuple[str | None, str | None] = (None, None),
    *,
    program: str | None = None,
) -> None:
    """Keep the label and the access key of the access the session was provisioned with (`runner.session.model_label`,
    `model_key`): they survive a pause, a restart of the daemon and a binding the renewal dropped. `bound`: the
    provider family and model the hub bound the session to (`Desired.bound_family`, `bound_model_id`; ADR-791,
    ADR-818 section 11) - kept with the session once (`bound_family`, `bound_model_id`), so the check of what this
    device serves (`binding`, `model.gateways.misbound`) knows it without the session's entry; this device binds
    nothing itself. `program`: the agent program the session was provisioned for (`runner.session.agent_program`,
    kept once; None writes nothing): the rule of production logs reads it (`loki.reads.task_outside`,
    `provision.LOG_PROGRAMS`), since the access kinds of every provider family have the same names."""
    family, model = bound
    async with store_session(env.context.pool) as conn:
        await conn.execute(
            "UPDATE runner.session SET model_label = %s, model_key = %s, bound_family = COALESCE(bound_family, %s),"
            " bound_model_id = CASE WHEN bound_family IS NULL THEN %s ELSE bound_model_id END,"
            " agent_program = COALESCE(agent_program, %s) WHERE id = %s",
            (label, key, family, model, program, session_id),
        )


HELD_NONE = ""
"""`runner.session.held_holder` of a session whose guest provably holds no credential (`keep_held`)."""


def holder_of(stamp: Stamp) -> str:
    """The holder a provisioning names, as the session's row keeps it (`keep_held`, never a secret): an entry of the
    organization's pool by its name, the relay form (no secret on the device), else the owner and - for a kind of
    `by_record` - its record."""
    if stamp.grant is not None:
        return "relay"
    if stamp.operator is not None:
        return "entry:" + stamp.operator[0]
    return "owner:" + stamp.owner_id + ("" if stamp.record is None else ":" + stamp.record)


async def keep_held(
    env: Any, session_id: str, holder: str | None, kind: str | None = None, confirmed: bool = True
) -> None:
    """Keep the holder of the credential the session's guest holds (`runner.session.held_holder`, the runner migration
    `20261223180457_session_held_holder`) and its access kind (`held_access`, `20261223201504_session_held_access`) in
    one statement: `holder_of` and `Stamp.access` of a delivery once the guest took it; before a delivery that changes
    either the holder and kind the guest may hold afterwards (`before_delivery`); None (unknown) while the guest may
    hold either of two; `HELD_NONE` (no kind) only when the guest provably holds nothing. It survives a restart of the
    daemon, whose stamps live in memory only. A `confirmed` write - the guest took the delivery or provably holds
    nothing - clears the mark of a holder the upgrade guessed (`backfilled`); the write-ahead of an unconfirmed
    delivery and the restore after a refusal (`before_delivery`, `after_refusal`) keep it."""
    async with store_session(env.context.pool) as conn:
        await conn.execute(
            "UPDATE runner.session SET held_holder = %s, held_access = %s,"
            " held_backfilled = held_backfilled AND NOT %s WHERE id = %s",
            (holder, kind, confirmed, session_id),
        )


async def held(env: Any, session_id: str) -> str | None:
    """The holder `keep_held` kept for the session; None when it is unknown (a session provisioned before it, or a
    delivery that changed it whose outcome is not known)."""
    async with store_session(env.context.pool) as conn:
        cur = await conn.execute("SELECT held_holder FROM runner.session WHERE id = %s", (session_id,))
        row = await cur.fetchone()
    return None if row is None else cast(str | None, row[0])


async def held_access(env: Any, session_id: str) -> str | None:
    """The access kind `keep_held` kept with the holder (`runner.session.held_access`); None when it is not known (a
    delivery of another kind whose outcome is not known, an unknown or empty holder, a session from before it)."""
    async with store_session(env.context.pool) as conn:
        cur = await conn.execute("SELECT held_access FROM runner.session WHERE id = %s", (session_id,))
        row = await cur.fetchone()
    return None if row is None else cast(str | None, row[0])


async def backfilled(env: Any, session_id: str) -> bool:
    """Whether the holder the session's row keeps is the guess of the runner migration
    `20261224013500_session_held_holder_backfill` (`runner.session.held_backfilled`) that no delivery confirmed yet: a
    row an interrupted change of the holder left NULL got the former evidence, which may not be what the guest holds."""
    async with store_session(env.context.pool) as conn:
        cur = await conn.execute("SELECT held_backfilled FROM runner.session WHERE id = %s", (session_id,))
        row = await cur.fetchone()
    return row is not None and bool(row[0])


Held = tuple[str | None, str | None]
"""`(held_holder, held_access)` of a session's row (`before_delivery`, `after_refusal`)."""


def _same_owner(kept: str | None, holder: str) -> bool:
    """Both name the same owner's credential and not two different records of it: the same holder, or a move between an
    owner's API key and subscription, of which only the subscription names its record (`holder_of`)."""
    owner = owner_held(kept, "")
    if kept is None or not holder.startswith("owner:") or owner != owner_held(holder, ""):
        return kept == holder
    return None in (record_held(kept), record_held(holder)) or kept == holder


async def before_delivery(env: Any, session_id: str, holder: str, kind: str) -> Held:
    """The write-ahead of every delivery of a credential (the start's and the resume's, `sessions.start.Starter`, a
    renewal and a reprovisioning, `model.gateways._deliver`): the holder and access kind the session's row keeps are
    made true for every outcome of the delivery of `holder` with `kind` before it goes out - unchanged when they are
    those already, `holder` and `kind` while the guest provably holds nothing (`HELD_NONE`), `holder` with no known
    kind for an in-place switch of the kind of the same holder (a subagent's `subscription` <-> `api_key`,
    `model.gateways._other_kind`: the guest may hold either kind), else None (unknown: the guest may hold the former
    holder or `holder`, also when the daemon stops or the store fails between the delivery and its record). Returns the
    values before, which only a refusal the guest made before it took anything puts back (`after_refusal`)."""
    before = (await held(env, session_id), await held_access(env, session_id))
    if before == (holder, kind):
        return before
    if before[0] == HELD_NONE:
        await keep_held(env, session_id, holder, kind)
    elif _same_owner(before[0], holder):
        await keep_held(env, session_id, holder, None, confirmed=False)
    else:
        await keep_held(env, session_id, None, None, confirmed=False)
    return before


async def after_refusal(env: Any, session_id: str, before: Held, holder: str, kind: str) -> None:
    """A delivery of `holder` with `kind` the guest provably did not take (`guestlink.errors.credential_not_taken`):
    the values `before_delivery` replaced are true again, also a guessed holder's mark (`backfilled`)."""
    if before != (holder, kind):
        await keep_held(env, session_id, *before, confirmed=False)


def owner_held(kept: str | None, owner: str) -> str | None:
    """The owner whose record the guest holds by the holder the session's row keeps (`held`; `owner`: the session's
    owner): that owner for `owner:<owner>[:<record>]`, the session's owner for the relay form, nobody (None) for an
    entry of the organization's pool and for `HELD_NONE`, and `UNKNOWN_HOLDER` when it is unknown (None)."""
    if kept is None:
        return UNKNOWN_HOLDER
    if kept == "relay":
        return owner
    if kept.startswith("owner:"):
        return kept.split(":")[1]
    return None


def record_held(kept: str | None) -> str | None:
    """The record the guest holds by the holder the session's row keeps (`held`, `owner:<owner>:<record>`); None when
    it names none."""
    parts = [] if kept is None or not kept.startswith("owner:") else kept.split(":")
    return parts[2] if len(parts) > 2 else None


UNKNOWN_HOLDER = "?"
"""`owner_held` of a holder that is not known (`runner.session.held_holder` NULL): the guest may hold the session's
owner's record or another owner's (the organization's of a further family); every decision treats it conservatively."""


async def record_present(env: Any, stamp: Stamp | None, program: str | None) -> bool:
    """The record a provisioning was opened from (`Stamp.record`, a further family's direct login: the owner's own or
    the organization's) is still the one this device caches for its owner and kind - read under the session's lock
    before a resume delivers it (`prompts.resume.Resumer._resume`): a purge deletes the cached record before its
    listener decides the sessions (`credentials.cache.purge`), so a record deleted between its opening and the delivery
    is seen here, also one whose purge found the session without that stamp. A provisioning of the owner's own direct
    record that names no record ID (the first program's subscription and API key) is checked the same way on the ID of
    the record it opened from (`Stamp.opened`): exactly that record of the owner and kind is still cached - its purge
    leaves no row or, once another record of the kind was cached after it, another ID at any version, and the purge's
    listener skips a session whose installed holder is another one (a pool entry, an empty holder, another access kind),
    so only this check sees it (Review 2 of #2349 and of #2365); such a stamp without that ID is never delivered. An
    organization's further record of the second program is looked up by its ID as well (`program_records.held`). A
    local read of the cache only: no fetch, no purge. False without a stamp; True for the pool's entries and the relay,
    which their own rules decide, and for an access kind without an owner's record (DFX access)."""
    if stamp is None:
        return False
    family = provision.family_of(program)
    if stamp.operator is not None or stamp.grant is not None or family is None:
        return True
    try:
        kind = provision.credential_kind(family, stamp.access)
    except KeyError:
        return True  # an access kind without an owner's record of the family names none
    async with store_session(env.context.pool) as conn:
        expected = stamp.record if stamp.record is not None else stamp.opened
        return expected is not None and await program_records.held(conn, stamp.owner_id, kind, expected)


async def stored_access(env: Any, session: records.LocalSession) -> tuple[str, str | None] | None:
    """`(label, access key)` of the access a provisioned session runs on (`model_access` set), None when it is not
    known.

    Label and key are those its last start or resume stored (`remember`; a provisioning from another entry of the
    organization's subscriptions in place updates the key, `operator.bind`); a binding names the entry the session is
    on now. `model_access` alone does not tell the owner's own subscription from a subscription of the organization
    (both are `subscription`): for a session started before the label was stored a binding still names the entry,
    and a `subscription` without either is unknown."""
    async with store_session(env.context.pool) as conn:
        row = await (await conn.execute(LABEL_SQL, (session.id,))).fetchone()
    assert row is not None  # the session's own row
    label, key = row
    name = await operator.bound(env.context, session.id) if session.model_access == "subscription" else None
    if name is not None and label in (None, OPERATOR):
        return OPERATOR, limits.operator_key(name)
    if label is not None:
        return label, key
    if session.model_access == "subscription":
        return None
    return str(session.model_access), limits.access_key(env, session, None)
