"""Model access of a session start: selection, credential and gateway provisioning body (05-runner.md sections 6.1
step 3, 10.1-10.3, 2.6; 03-api.md section 7.1; ADR-010, ADR-026, ADR-052; KOR-50, ADR-081 sections 1 and 3).

`resolve(env, desired)` is called by the session start (and the resume) of the session area. It walks the steps the
owner's preference allows (`plan`: `auto` = own subscription -> own API key -> operator pool -> platform; the explicit
`subscription` = own subscription -> operator pool; an explicit `api_key` or `platform` only its own kind, without any
fallback) and takes the first access this device can serve that is not used up (`model.limits`):

- `subscription` / `api_key`: the owner's `claude_subscription` / `anthropic_api_key` credential opens on this device
  (`credentials.cache.opened`: cached record, else fetched on demand; verified, decrypted for this call only). A
  missing record skips the step; a record this device cannot open (no `CK`), a malformed body or a hub/transport
  failure while fetching makes it unusable for now (`owner_status`). The owner's own subscription is skipped while
  `own:<owner_id>` is used up, and counts as missing while the hub lists the owner in `subscriptions.duplicates`
  (`duplicate`, HOT-39: the account is already a subscription of one of the owner's organizations, which serves the
  owner's sessions from the pool; the copy would spend the same quota twice and first);
- operator subscription (`model.operator`, KOR-23, ADR-052): a session of an organization the verified platform log
  (or `OPERATOR_SUBSCRIPTION_ORGS`) grants the pool takes a usable file that is not used up, the one with the most
  room first (`operator.Pool.choose`). It is reported as `subscription` like the owner's own; the session is bound to
  the file (`operator.bind`) and the stamp carries the file's name and identity, so the renewal follows the file;
- `platform`: a usable `OPENROUTER_KEY_FILE` of a platform device, or the limited DFX key of an org device
  (`SessionEnv.platform_key(org_id)`, ADR-081 section 7; skipped while `dfxkey:<device_id>` is limited). When the
  organization has spent its daily platform budget (`platform_budget` of `GET /v1/device/state`) the start is refused
  with `budget_exceeded` (the gateway refuses further requests of running sessions itself with `429 budget_exceeded`).

**Cost classes** (ADR-081 section 1): the owner's own subscription and API key are `own`; the operator pool and
`platform` are `dfx`. An owner **belongs to `own`** when a step of the preference names an own credential and the
owner has such a record (`owner_status` is not `MISSING`); then a `dfx` step is taken only when the owner's setting
`fallback.own_to_dfx` or the task's consent allows it (`model.policy`), never silently - neither because the own
access is used up nor because it cannot be used right now. `platform` after a used-up operator pool needs
`fallback.operator_to_platform` (default on). The result depends only on the stored limits, the latest quota
readings, the bindings and the settings. A session the desired state does not list yet (a subagent right after its
`subagent.request`) follows the settings of its parent's entry (`policy.settings`, HOT-31), so it crosses to a `dfx`
access exactly when its main session would. A session with a required model (`Desired.model_required`: the model
chosen for its task, ADR-641 section 2, or the `model_id` a subagent asked for, HOT-31) takes only steps whose
catalog allows that model (`serves`): a DeepSeek model therefore goes to `platform` instead of silently running a
Claude model on a subscription, under the same class rules; `refusal` names why a probe found no access for it. On a
subscription such a session also counts the week of its model's family (ADR-641 section 6): the owner's own
subscription and an operator entry whose latest reading shows that week used up (`limits.Limits.week_until`) are
skipped for it, with that week's reset as their release time (`_week`; the operator's `week`).

Nothing allowed is left: with a release time among the skipped accesses (an own credential that cannot be used now:
`now + limits.RECHECK_S`) the result is a **wait** (`Wait`: `until` = the earliest release, `choice` = a `dfx` access
is barred only by the crossing rule, never while the organization's credit is exhausted). A new **main session** then
starts on the skipped access with the earliest release (`Resolved.wait`; its pause is recorded by `hold`, and
`model.session_request` keeps its first prompt back); without one that can be started (an own credential that does
not open) and without any release time the start fails with `model_access_unavailable` as before. A **subagent**
fails with `model_quota_exhausted` (towards a hub without `model_fallback.api`: `model_access_unavailable`).
`decide(env, desired)` answers what a start or resume would get now without binding anything (`model.fallback`).

**Production logs stay with Anthropic** (ADR-775 section 3): once the task has read production logs (`logs_read`:
the hub's mark `logs_read` of the desired state, which outlives the task's close, the wipe of a closed task and a move
to another device, or a `loki.query` of the task executing or succeeded here, `loki.reads.task_read`), a step
outside Anthropic (`anthropic`: `platform`) is skipped for every start, resume and fallback of the task's sessions
(`Walk.logs`), whatever the settings allow. What is left decides as for any used-up access: a running session waits
(`model_quota_exhausted` with `wait_until`) or keeps its access, a subagent ends with `model_quota_exhausted`, and a
start or resume without any Anthropic access left fails with `model_quota_exhausted` (towards a hub without
`model_fallback.api`: `model_access_unavailable`) instead of moving to the platform access; the log line
`model_logs_kept session_id=...` names it, and a subagent that requires a model of another access gets `LOGS` as its
refusal.

A resume that moves a session to another access because its access was used up, could not be used (also: the owner's
own record of it was removed, cause `unusable`; ADR-081 section 4 point 9), or was released again writes the audit
`session.model_switched` (towards a hub with `model_fallback.api`). What the session ran on is the label and the
access key the last resolution stored (`runner.session.model_label`, `model_key`), which survive a pause and a restart
(so a move away from a used-up pool entry is `exhausted` after a pause as well); a session whose former access
is not known (a `subscription` without a stored label and without a binding to the pool) reports no switch. An own
`claude_subscription` record with the body of a further subscription (measured only, or shared) is no own access:
it counts as missing, not as unusable. A resolution is a new provisioning: a withdrawal of the session's former access
(`model.gateways`) no longer applies to it.

The result carries the `Choice` (kind, model, model environment of 05 section 10.3) and the body of `PUT
.../credential` (`model.provision`), which holds the secret: it is handed to the guest and dropped, never logged or
stored. What was provisioned (kind, owner, record version, budget, a digest of the platform key - never the key) is
remembered per daemon (`Provisions`) so the refresh of `model.gateways` sees changes.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from agent_runner.billing import state as billing
from agent_runner.credentials import cache
from agent_runner.errors import RunnerError
from agent_runner.loki import claims as log_claims
from agent_runner.loki import reads as log_reads
from agent_runner.model import (
    dfxkey,
    exhaustion,
    hosted,
    limits,
    operator,
    pauses,
    policy,
    provision,
    selection,
    uncounted,
)
from agent_runner.model.limits import Limits
from agent_runner.model.selection import Choice
from agent_runner.orgs.db import session as store_session
from agent_runner.sessions import records
from agent_runner.sessions.desired import Desired
from agent_runner.sessions.records import time_text

UNAVAILABLE = "model_access_unavailable"
QUOTA = "model_quota_exhausted"
UNKNOWN_VERSION = -1
"""Stamp version when the record changed while it was opened: the next renewal provisions again."""
BUDGET = "budget_exceeded"
DEFAULT_UPSTREAM_ANTHROPIC = "https://api.anthropic.com"
ATTRIBUTE = "model_provisions"
OPERATOR = "operator"
"""The step of the operator's pool in the order of `resolve` (reported as `subscription`)."""
LOGS = (
    "This task has read production logs, which may carry personal data: its sessions run only on an Anthropic model"
    " access (the owner's Claude subscription or Anthropic API key, or the operator's Claude subscription), never on"
    " DFX model access."
)


class AccessRefused(Exception):
    """No model access for the session: `reason` is a session failure reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ClaimUnanswered(AccessRefused):
    """The hub did not answer the claim of a start outside Anthropic (`loki.claims`, ADR-775 section 3): a start or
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


@dataclass
class Provisions:
    """Session ID -> `Stamp` of its last provisioning, per daemon."""

    stamps: dict[str, Stamp] = field(default_factory=dict)
    subscribed: bool = False
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    """One lock per session: renewal and withdrawal of a session never interleave (`model.gateways`)."""
    withdrawn: set[str] = field(default_factory=set)
    refused: set[str] = field(default_factory=set)
    """Sessions whose gateway refused a model of another provider family (`model.usage`, ADR-791 section 5): the
    renewal ends them with `model_not_allowed` (`model.gateways.misbound`)."""

    def lock(self, session_id: str) -> asyncio.Lock:
        return self.locks.setdefault(session_id, asyncio.Lock())


def provisions(context: Any) -> Provisions:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Provisions):
        return found
    created = Provisions()
    setattr(context, ATTRIBUTE, created)
    return created


@dataclass(frozen=True)
class Wait:
    """No allowed access is left (ADR-081 section 3): the earliest release `until` among the skipped accesses and
    `choice` = a DFX access would be available but the crossing rule bars it."""

    until: float
    choice: bool


@dataclass(frozen=True)
class Resolved:
    choice: Choice
    credential: dict[str, Any]
    stamp: Stamp
    label: str = ""
    """`subscription`, `api_key` (the owner's own), `operator` (a file of the operator's pool) or `platform`."""
    key: str | None = None
    """The access key of an access that can run out (`model.limits`), else None."""
    wait: Wait | None = None
    """Set when the session starts on the access with the earliest release and waits (ADR-081 section 3)."""

    def __repr__(self) -> str:
        return f"Resolved(access={self.choice.access!r}, model_id={self.choice.model_id!r}, credential=<redacted>)"


def upstream_anthropic(context: Any) -> str:
    """`AGENT_RUNNER_MODEL_UPSTREAM_ANTHROPIC` of the daemon configuration."""
    config = getattr(context, "config", None)
    value = getattr(config, "model_upstream_anthropic", None)
    return value if isinstance(value, str) else DEFAULT_UPSTREAM_ANTHROPIC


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


async def owner_status(env: Any, owner: str, credential_kind: str) -> tuple[str, int] | str:
    """`(secret, record version)` of the owner's credential when it opens on this device, `MISSING` when the owner has
    no such record, when the record carries the body of a further subscription (measured only, or shared: never the
    owner's own access) or when there is no daemon context to ask, else `UNUSABLE` (no `CK`, another malformed body,
    the hub or the transport failed while fetching). The version is the cached one before and after opening; when they
    differ (a new version arrived meanwhile) it is `UNKNOWN_VERSION`, so the stamp never claims a version the gateway
    does not hold."""
    if env.context is None:
        return MISSING
    return await _opened(env, owner, credential_kind)


async def _opened(env: Any, owner: str, credential_kind: str) -> tuple[str, int] | str:
    context = env.context
    try:
        async with store_session(context.pool) as conn:
            before = await cache.cached(conn, owner, credential_kind)
        async with cache.opened(context, owner, credential_kind) as body:
            further = provision.further(credential_kind, body)
            secret = provision.owner_secret(credential_kind, body)
        async with store_session(context.pool) as conn:
            found = await cache.cached(conn, owner, credential_kind)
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
        # a further subscription (measured, or shared with organizations) never serves its owner's own sessions: for
        # the choice it is no own subscription at all, not an unusable one (no `own` class, no switch cause)
        if not further:
            _line(env, f"credential_unusable owner={owner} kind={credential_kind} reason=body")
        return MISSING if further else UNUSABLE
    if found is None or (before is not None and before[0] != found[0]):
        return secret, UNKNOWN_VERSION
    return secret, found[0]


def _select(env: Any, request: selection.Request) -> Choice | None:
    try:
        return selection.select(request, catalog=env.catalog, strategies=env.strategies)
    except RunnerError:
        return None


async def platform_body(
    env: Any, org_id: str, key: str, vm_id: str | None = None
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The platform provisioning with the budget of the organization: the hub's amount plus what it has not counted
    yet, and the journal position of the session's VM (`model.uncounted`, KOR-10)."""
    desired = env.desired  # one snapshot: the reconcile step may replace it while the store is read
    budget = await uncounted.budget(env, desired, provision.platform_budget(desired, org_id), org_id, vm_id)
    body = provision.platform_credential(key=key, upstream=env.upstream_openrouter, catalog=env.catalog, budget=budget)
    return body, budget


def plan(kinds: tuple[str, ...]) -> list[str]:
    """The steps of `resolve`: the access kinds of the preference plus the operator's pool after the subscription
    (and the API key), before `platform`."""
    steps = list(kinds)
    if "subscription" in steps:
        steps.insert(steps.index("platform") if "platform" in steps else len(steps), OPERATOR)
    return steps


# -- the walk over the steps (ADR-081 section 3) ------------------------------------------------------------------

Build = Callable[[], Awaitable[Resolved]]
PROBE_KEY = "probe"
"""The key a probe (`decide`) builds with: nothing it builds is ever provisioned."""
DFX_STEPS = frozenset({OPERATOR, "platform"})
KIND_OF = {"subscription": "subscription", "api_key": "api_key", OPERATOR: OPERATOR, "platform": "platform"}
"""The access value of the audit `session.model_switched` of each label (the operator's pool as `operator`)."""
CLAUDE, OPENROUTER = "claude", "openrouter"
FAMILY_OF = {"subscription": CLAUDE, "api_key": CLAUDE, OPERATOR: CLAUDE, "platform": OPENROUTER}
"""The provider family of each step, label and access kind (ADR-791): the owner's subscription and API key and the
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


def family_kinds(kinds: tuple[str, ...], family: str) -> tuple[str, ...]:
    """The access kinds a session bound to `family` walks: those of the owner's preference in that family, else -
    the preference changed to another family after the session was bound - every kind of the family in the order of
    `auto`. The other family's kinds are never walked, so they neither serve the session nor put the owner into the
    cost class `own` for it (a session bound to DFX access is on it already: no crossing)."""
    kept = tuple(kind for kind in kinds if FAMILY_OF[kind] == family)
    return kept or tuple(kind for kind in selection.AUTO_ORDER if FAMILY_OF[kind] == family)


async def binding(env: Any, desired: Desired) -> tuple[str | None, str | None]:
    """`(family, model)` the session is bound to (ADR-791): what its first resolution on this device stored
    (`runner.session.bound_family`/`bound_model_id`), else the hub's binding (`Desired.bound_family`, also that of a
    session it continues on this device after a failure elsewhere); `(None, None)` while it is not bound."""
    if env.context is not None:
        async with store_session(env.context.pool) as conn:
            row = await (await conn.execute(BINDING_SQL, (desired.session_id,))).fetchone()
        if row is not None and row[0] is not None:
            return row[0], row[1]
    return desired.bound_family, desired.bound_model_id


async def bound(env: Any, desired: Desired) -> Desired:
    """The session as its walk serves it (ADR-791): a bound session runs only on its family and on its bound model -
    the model as a required model, the family's default (no model) for none -, whatever its preferences say; an
    unbound one as its entry says. A binding to a model of the other family is refused (`NOT_ALLOWED`); a model of its
    own family that this device's catalog does not list stays a required model (no access serves it: a wait or
    `model_access_unavailable`, as for any required model)."""
    family, model = await binding(env, desired)
    if family is None:
        return desired
    if foreign(env.catalog, family, model):
        raise AccessRefused(NOT_ALLOWED)
    return replace(
        desired, bound_family=family, bound_model_id=model, model_id_pref=model, model_required=model is not None
    )


@dataclass
class Walk:
    """What the walk over the steps found: an access, or the skipped accesses with their release time (and how to
    start on them), whether a DFX access is barred only by the crossing rule, and whether an own credential could
    not be used."""

    found: Resolved | None = None
    releases: list[tuple[float, Build | None]] = field(default_factory=list)
    choice: bool = False
    unusable: bool = False
    fitting: list[str] = field(default_factory=list)
    """The steps whose access serves the required model (`Desired.model_required`; every step without one)."""
    barred: bool = False
    """A step that serves the required model was barred by the crossing rule."""
    budget: bool = False
    """A probe found the organization's platform budget spent."""
    missing: set[str] = field(default_factory=set)
    """The own steps (`subscription`, `api_key`) of the preference for which the owner has no record (removed)."""
    logs: bool = False
    """A step outside Anthropic was skipped because the task has read production logs (module docstring)."""

    def wait(self, state: Any, org_id: str) -> Wait | None:
        if not self.releases:
            return None
        until = min(when for when, _build in self.releases)
        return Wait(until=until, choice=self.choice and not billing.exhausted(state, org_id))

    def earliest(self) -> Build | None:
        """How to start on the skipped access with the earliest release (an own credential that does not open: none)."""
        startable = [(when, index, build) for index, (when, build) in enumerate(self.releases) if build is not None]
        return min(startable, key=lambda item: item[:2])[2] if startable else None


async def _limits(env: Any) -> Limits | None:
    return None if env.context is None else await limits.load(env.context)


def _active(known: Limits | None, key: str | None) -> limits.Limit | None:
    return None if known is None or key is None else known.active(key)


def _now(env: Any, known: Limits | None) -> float:
    return env.wall() if known is None else known.wall()


async def _operator_resolved(
    env: Any, desired: Desired, base: selection.Request, name: str, held: tuple[str, operator.Identity], *, bind: bool
) -> Resolved:
    token, identity = held
    choice = _select(env, replace(base, preference="subscription", credentials=frozenset({"subscription"})))
    assert choice is not None  # the owner's subscription strategy always serves a credential it is given
    body = provision.owner_credential(
        kind="subscription", secret=token, upstream=upstream_anthropic(env.context), catalog=env.catalog
    )
    if bind:
        pool = operator.pool_for(env.context)
        assert pool is not None
        await operator.bind(env.context, pool, desired.session_id, name)
        _line(env, f"operator_subscription session_id={desired.session_id} file={name}")
    stamp = Stamp(access="subscription", owner_id=desired.owner_id, operator=(name, identity))
    return Resolved(choice=choice, credential=body, stamp=stamp, label=OPERATOR, key=limits.operator_key(name))


def _week(desired: Desired) -> str | None:
    """The model whose week of its family a subscription must have left: the required model (ADR-641 section 6), else
    None - a session without one counts the whole windows only."""
    return desired.model_id_pref if desired.model_required else None


async def _own_step(
    env: Any, desired: Desired, base: selection.Request, kind: str, status: tuple[str, int] | str, *, walk: Walk
) -> None:
    known = await _limits(env)
    if isinstance(status, str):
        walk.unusable = True
        assert known is not None  # without a daemon context no own credential is known (`owner_status`)
        walk.releases.append((known.recheck(f"{limits.own_key(desired.owner_id)}:{kind}", known.wall()), None))
        return
    secret, version = status
    choice = _select(env, replace(base, preference=kind, credentials=frozenset({kind})))
    if choice is None:
        return
    key = limits.own_key(desired.owner_id) if kind == "subscription" else None

    async def build() -> Resolved:
        upstream = upstream_anthropic(env.context)
        body = provision.owner_credential(kind=kind, secret=secret, upstream=upstream, catalog=env.catalog)
        stamp = Stamp(access=kind, owner_id=desired.owner_id, version=version)
        return Resolved(choice=choice, credential=body, stamp=stamp, label=kind, key=key)

    limit = _active(known, key)
    # a required model also waits for the week of its family (ADR-641 section 6); the whole windows count as before
    weekly = None if known is None or key is None else known.week_until(key, _week(desired))
    ends = [until for until in (None if limit is None else limit.until, weekly) if until is not None]
    if ends:
        walk.releases.append((max(ends), build))
        return
    walk.found = await build()


async def _operator_step(env: Any, desired: Desired, base: selection.Request, walk: Walk, *, probe: bool) -> bool:
    """The operator's pool; True when the organization may use it and every file is used up. A file that refused the
    session's model is left out (HOT-26)."""
    found = _select(env, replace(base, preference="subscription", credentials=frozenset({"subscription"})))
    model = None if found is None else found.model_id
    week = _week(desired)
    if probe:
        name = await operator.peek(env.context, desired.org_id, model, week)
        pool = operator.pool_for(env.context)
        held = None if name is None or pool is None else pool.current(name)
        if name is not None and held is not None:
            walk.found = await _operator_resolved(env, desired, base, name, held, bind=False)
            return False
    else:
        picked = await operator.pick(env.context, desired.org_id, model, week)
        if picked is not None:
            name, token, identity = picked
            walk.found = await _operator_resolved(env, desired, base, name, (token, identity), bind=True)
            return False
    used = operator.used_up(env.context, desired.org_id, model, week)
    if not used:
        return False
    until, first = used[0]

    async def build() -> Resolved:
        held = operator.held(env.context, first, week)
        assert held is not None  # a used-up file stays in the pool while the walk runs
        return await _operator_resolved(env, desired, base, first, held, bind=not probe)

    walk.releases.append((until, build))
    return True


def _dfx_key(env: Any) -> str | None:
    return limits.dfx_key(env.device_id) if env.device_kind == "org" else None


def _key_held(env: Any, org_id: str) -> bool:
    """A key of the `platform` access exists for the organization, without opening a DFX envelope (an org device asks
    `model.dfxkey.has_key`)."""
    if env.device_kind == "org" and env.context is not None:
        return dfxkey.has_key(env.context, org_id)
    return env.platform_key(org_id) is not None


async def _platform_step(env: Any, desired: Desired, base: selection.Request, walk: Walk, *, probe: bool) -> None:
    # a probe builds no credential that is ever sent: it only learns whether a key exists
    key = (PROBE_KEY if _key_held(env, desired.org_id) else None) if probe else env.platform_key(desired.org_id)
    if key is None:
        return
    choice = _select(env, replace(base, preference="platform", platform_key_available=True))
    if choice is None:
        return
    dfx = _dfx_key(env)

    async def build() -> Resolved:
        body, budget = await platform_body(env, desired.org_id, key)
        if provision.budget_exhausted(budget):
            raise AccessRefused(BUDGET)
        stamp = Stamp(
            access="platform", owner_id=desired.owner_id, key_digest=key_digest(key), budget=budget_stamp(budget)
        )
        return Resolved(choice=choice, credential=body, stamp=stamp, label="platform", key=dfx)

    limit = _active(await _limits(env), dfx)
    if limit is not None:
        assert limit.until is not None
        walk.releases.append((limit.until, build))
        return
    if not probe:
        walk.found = await build()
        return
    try:
        walk.found = await build()
    except AccessRefused:
        walk.budget = True


async def _offered(env: Any, desired: Desired, step: str) -> bool:
    """A `dfx` step that the crossing rule bars would have an access now (the `choice` of a wait)."""
    if step == OPERATOR:
        return await operator.peek(env.context, desired.org_id) is not None
    return _key_held(env, desired.org_id) and _active(await _limits(env), _dfx_key(env)) is None


def anthropic(step: str) -> bool:
    """The access of `step` runs Anthropic's models: the kinds of `provision.CREDENTIAL_KINDS` (`loki.access.
    ANTHROPIC_ACCESS`); the operator's pool is reported as `subscription`."""
    return ("subscription" if step == OPERATOR else step) in provision.CREDENTIAL_KINDS


async def logs_read(env: Any, desired: Desired) -> bool:
    """The session's task has read production logs: the hub marks it in the desired state (`policy.logs_read`, from its
    record of the log queries: it survives the task's close, the wipe of a closed task and a move to another device),
    or a `loki.query` of the task executes or succeeded on this device (`loki.reads.task_read`: the mark before the hub
    has sent its next desired state); without a daemon context only the hub's mark is known."""
    if policy.logs_read(env.desired, desired.task_id):
        return True
    if env.context is None:
        return False
    async with store_session(env.context.pool) as conn:
        return await log_reads.task_read(conn, desired.task_id)


def kept(found: Walk, step: str, *, logs: bool) -> bool:
    """`step` is left out because the task has read production logs (`logs`) and its access is outside Anthropic:
    production logs never leave Anthropic, whatever the settings allow (`Walk.logs` records it)."""
    if not logs or anthropic(step):
        return False
    found.logs = True
    return True


async def _claimed(env: Any, desired: Desired, found: Walk) -> bool:
    """A start or resume on the `platform` step - the only step outside Anthropic (`anthropic`) - is claimed at the hub
    first while the hub asks for it (`loki.claims`, ADR-775 section 3: a log query on another device this device has
    not heard of yet); a refusal because the task read production logs leaves the step out as `kept` does. A claim
    the hub does not answer ends the walk with `ClaimUnanswered`: the start or resume is tried again, never moved
    outside on a guess."""
    answer = await log_claims.claim(env.context, env.desired, desired.session_id)
    if answer == log_claims.UNANSWERED:
        raise ClaimUnanswered
    if answer == log_claims.READ:
        found.logs = True
        return False
    return True


def serves(env: Any, desired: Desired, step: str) -> bool:
    """The access of `step` may run the session's model: never when the step is of another provider family than the
    one the session is bound to (`Desired.bound_family`, ADR-791); else always, unless the model is required
    (`Desired.model_required`) and the catalog does not allow it for the step's access kind."""
    if desired.bound_family is not None and FAMILY_OF[step] != desired.bound_family:
        return False
    if not desired.model_required:
        return True
    kind = "subscription" if step == OPERATOR else step
    return desired.model_id_pref in env.catalog.policy(kind).allowed


def refusal(env: Any, desired: Desired, found: Walk) -> tuple[str, str] | None:
    """Why a subagent that requires its model gets no access for it (operation error code and sentence), None when it
    gets one or only waits for a used-up access (the start then fails `model_quota_exhausted` as for any subagent).
    Only a probe's walk (`walk(probe=True)`) is judged."""
    if not desired.model_required or found.found is not None or found.releases:
        return None
    model = desired.model_id_pref
    if found.logs:
        return "model_not_allowed", f"The model {model} needs DFX model access. {LOGS}"
    if found.budget:
        return BUDGET, f"The model {model} needs DFX model access and the organization's platform budget is spent."
    if found.barred:
        return "model_not_allowed", (
            f"The model {model} needs DFX model access: the owner's setting fallback.own_to_dfx or the task's"
            " consent to DFX access must allow it."
        )
    if not found.fitting:
        return "model_not_allowed", (
            f"The model {model} is not served by any model access of the owner's preference"
            f" {desired.model_access_pref}."
        )
    return "model_not_allowed", f"No model access that serves the model {model} is available on this device."


def duplicate(state: Mapping[str, Any] | None, owner: str) -> bool:
    """The hub lists the owner in `subscriptions.duplicates` of the desired state: the owner's own subscription is an
    account that already is a subscription of one of the owner's organizations (HOT-39, ADR-081 section 8)."""
    section = None if state is None else state.get("subscriptions")
    listed = section.get("duplicates") if isinstance(section, Mapping) else None
    return isinstance(listed, list) and owner in listed


async def _hosted_step(env: Any, desired: Desired, base: selection.Request, found: Walk, *, probe: bool) -> bool:
    """The hosted orchestrator's whole walk: the pool of an organization of its owner, never the owner's own access
    and never `platform` (`model.hosted`, ADR-320 change of 2026-12-04); False for every other session. A required
    model the pool's catalog does not allow (`serves`, ADR-641 section 2) leaves the walk without an access: the
    session is never run on another model."""
    pooled = await hosted.pool_org(env, desired)
    if pooled is None:
        return False
    if not serves(env, desired, OPERATOR):
        return True
    found.fitting.append(OPERATOR)
    await _operator_step(env, replace(desired, org_id=pooled), base, found, probe=probe)
    return True


async def walk(env: Any, desired: Desired, *, probe: bool = False) -> Walk:
    """The steps of the preference (`plan`) in order, skipping used-up accesses; a step after the owner's own
    credential that is a `dfx` step only with the crossing rule (`policy.Settings.crossing`), `platform` after a
    used-up pool only with `operator_to_platform` (module docstring of `model.fallback`), and a step outside Anthropic
    never once the task has read production logs (`logs_read`, module docstring). `probe` changes nothing (no binding,
    no budget refusal). A bound session walks only the steps of its family, on its bound model (`bound`,
    `family_kinds`, ADR-791)."""
    try:
        kinds = selection.order(desired.model_access_pref)
    except RunnerError:
        raise AccessRefused(UNAVAILABLE) from None
    desired = await bound(env, desired)
    if desired.bound_family is not None:
        kinds = family_kinds(kinds, desired.bound_family)
    base = selection.Request(
        preference=desired.model_access_pref,
        model_pref=desired.model_id_pref,
        device_kind=env.device_kind,
        owner_id=desired.owner_id,
    )
    found = Walk()
    if await _hosted_step(env, desired, base, found, probe=probe):
        return found
    return await _steps(env, desired, base, kinds, found, probe=probe)


async def _steps(
    env: Any, desired: Desired, base: selection.Request, kinds: tuple[str, ...], found: Walk, *, probe: bool
) -> Walk:
    """The walk over the steps of the preference (`walk`)."""
    settings = policy.settings(
        env.desired,
        desired.session_id,
        task_id=desired.task_id,
        owner_id=desired.owner_id,
        parent_id=desired.parent_session_id,
    )
    own = pool_used_up = False
    logs = await logs_read(env, desired)
    for step in plan(kinds):
        fits = serves(env, desired, step)
        if step not in DFX_STEPS:
            if step == "subscription" and duplicate(env.desired, desired.owner_id):
                continue  # the account is an organization's subscription already (HOT-39): it serves from the pool
            status = await owner_status(env, desired.owner_id, provision.CREDENTIAL_KINDS[step])
            if status == MISSING:
                found.missing.add(step)
                continue
            own = True  # the owner belongs to `own` even when the required model needs another access
            if fits:
                found.fitting.append(step)
                await _own_step(env, desired, base, step, status, walk=found)
        elif not fits or kept(found, step, logs=logs):
            continue
        elif own and not settings.crossing:
            found.fitting.append(step)
            found.barred = True
            found.choice = found.choice or await _offered(env, desired, step)
            continue
        elif step == OPERATOR:
            found.fitting.append(step)
            pool_used_up = await _operator_step(env, desired, base, found, probe=probe)
        else:
            if pool_used_up and not settings.operator_to_platform:
                continue
            if not probe and not await _claimed(env, desired, found):
                continue
            found.fitting.append(step)
            await _platform_step(env, desired, base, found, probe=probe)
        if found.found is not None:
            break
    return found


async def decide(env: Any, desired: Desired) -> Resolved | Wait | None:
    """What a start or resume of the session would get now, without binding anything: an access, a wait, or None
    (no access and no release time)."""
    try:
        found = await walk(env, desired, probe=True)
    except AccessRefused:
        return None
    return found.found or found.wait(env.desired, desired.org_id)


async def resolve(env: Any, desired: Desired) -> Resolved:
    """The model access of a session start or resume (module docstring); `AccessRefused` when there is none. With a
    wait a main session starts on the skipped access with the earliest release and its pause is recorded (`hold`); a
    subagent fails with `model_quota_exhausted` (towards a hub without `model_fallback.api`:
    `model_access_unavailable`), and so does any session of a task that has read production logs when only an access
    outside Anthropic is left (`Walk.logs`)."""
    previous = None if env.context is None else await _previous(env, desired.session_id)
    found = await walk(env, desired)
    resolved = found.found
    if found.logs:
        _line(env, f"model_logs_kept session_id={desired.session_id} to={'-' if resolved is None else resolved.label}")
    if resolved is None:
        wait = found.wait(env.desired, desired.org_id)
        if wait is None and found.logs:
            # the platform access would serve it, but the task's production logs stay with Anthropic
            raise AccessRefused(QUOTA if policy.api(env.desired) else UNAVAILABLE)
        if wait is None:
            raise AccessRefused(UNAVAILABLE)
        if desired.depth > 0:
            raise AccessRefused(QUOTA if policy.api(env.desired) else UNAVAILABLE)
        build = found.earliest()
        if build is None:
            raise AccessRefused(UNAVAILABLE)
        resolved = replace(await build(), wait=wait)
    if env.context is not None:
        provisions(env.context).stamps[desired.session_id] = resolved.stamp
        # a new provisioning: a withdrawal of the former access no longer applies (`model.gateways`)
        provisions(env.context).withdrawn.discard(desired.session_id)
        if resolved.stamp.operator is None:
            await operator.unbind(env.context, desired.session_id)
        await _remember(env, desired.session_id, resolved)
        await _audit(env, desired, previous, resolved, found.unusable, removed=previous_missing(previous, found))
        if resolved.wait is not None:
            await hold(env, desired, resolved)
    return resolved


def previous_missing(previous: tuple[str, str | None, str | None] | None, found: Walk) -> bool:
    """The session ran on an own access whose record the owner no longer has (removed: ADR-081 section 4 point 9)."""
    return previous is not None and previous[0] in found.missing


LABEL_SQL = "SELECT model_label, model_key FROM runner.session WHERE id = %s"


async def _remember(env: Any, session_id: str, resolved: Resolved) -> None:
    """Keep the label and the access key of the access the session resolved to (`runner.session.model_label`,
    `model_key`): they survive a pause, a restart of the daemon and a binding the renewal dropped, so the next
    resolution knows what the session ran on and whether that was used up. The first resolution also binds the session
    to the family of that access and to its model (`bound_family`, `bound_model_id`, ADR-791); a bound session keeps
    its binding (the walk served it from that family and on that model)."""
    family = FAMILY_OF[resolved.label]
    async with store_session(env.context.pool) as conn:
        await conn.execute(
            "UPDATE runner.session SET model_label = %s, model_key = %s, bound_family = COALESCE(bound_family, %s),"
            " bound_model_id = CASE WHEN bound_family IS NULL THEN %s ELSE bound_model_id END WHERE id = %s",
            (resolved.label, resolved.key, family, resolved.choice.model_id, session_id),
        )


async def stored_access(env: Any, session: records.LocalSession) -> tuple[str, str | None] | None:
    """`(label, access key)` of the access a resolved session runs on (`model_access` set), None when it is not known.

    Label and key are those the last resolution stored (`_remember`; a move to another entry of the pool in place by
    the renewal updates the key, `operator.bind`); a binding to the pool names the entry the session is on now.
    `model_access` alone does not tell the
    owner's own subscription from the operator's pool (both are `subscription`): for a session resolved before the
    label was stored a binding still names the pool, and a `subscription` without either is unknown."""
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
    return str(session.model_access), exhaustion.access_key(env, session, None)


async def _previous(env: Any, session_id: str) -> tuple[str, str | None, str | None] | None:
    """`(label, access key, model)` the session ran on before this resolution (`stored_access`), None for a new
    session and for one whose former access is not known - no switch is reported for it."""
    async with store_session(env.context.pool) as conn:
        session = await records.get(conn, session_id)
    if session is None or session.model_access is None:
        return None
    found = await stored_access(env, session)
    return None if found is None else (*found, session.model_id)


async def _audit(
    env: Any,
    desired: Desired,
    previous: tuple[str, str | None, str | None] | None,
    found: Resolved,
    unusable: bool,
    *,
    removed: bool = False,
) -> None:
    """`session.model_switched` when a resume moves the session to another access because its access was used up,
    could not be used (also: its own record was removed, `removed`), or was released again (ADR-081 section 5); only
    towards a hub with `model_fallback.api`."""
    if previous is None or previous[0] == found.label:
        return
    label, key, model = previous
    limit = _active(await _limits(env), key)
    async with store_session(env.context.pool) as conn:
        paused = await pauses.ever(conn, desired.session_id)
    if limit is not None:
        cause, until = "exhausted", limit.until
    elif removed:
        cause, until = "unusable", None
    elif paused:
        cause, until = "released", None
    elif unusable and label in ("subscription", "api_key"):
        cause, until = "unusable", None
    else:
        return
    _line(env, f"access_switched session_id={desired.session_id} from={label} to={found.label} cause={cause}")
    if not policy.api(env.desired):
        return
    detail = {
        "from_access": KIND_OF[label],
        "to_access": KIND_OF[found.label],
        "from_model": model,
        "to_model": found.choice.model_id,
        "cause": cause,
        "until": None if until is None else time_text(until),
    }
    audit = {
        "action": "session.model_switched",
        "result": "ok",
        "task_id": desired.task_id,
        "session_id": desired.session_id,
        "target_kind": "session",
        "target_id": desired.session_id,
        "detail": detail,
    }
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", audit)


async def hold(env: Any, desired: Desired, found: Resolved) -> None:
    """Record the wait of a main session that starts (or resumes) on a used-up access: paused before its first
    prompt (`model.pauses`, `model.fallback`)."""
    wait = found.wait
    assert wait is not None
    async with env.transaction() as conn:
        await pauses.record(
            conn,
            desired.session_id,
            kind=pauses.WAIT,
            interrupted=False,
            at=_now(env, await _limits(env)),
            until=wait.until,
            choice=wait.choice,
            from_access=found.label,
            from_model=found.choice.model_id,
        )
        await pauses.report(conn, env, desired.session_id, wait.until, wait.choice)
    pauses.pend(env.context, desired.session_id)
    _line(
        env,
        f"model_wait session_id={desired.session_id} until={time_text(wait.until)} choice={str(wait.choice).lower()}",
    )
