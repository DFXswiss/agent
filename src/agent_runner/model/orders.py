"""The access order of a session as the hub sends it (KONZEPT E-73, ADR-818 sections 5 to 7; 03-api.md section 6.1
`sessions[].access`, `contracts/common.json#/$defs/access_order`).

The hub decides which model access a session runs on; this device carries the order out and chooses nothing
(`model.ordered`). This module holds what every part of the runner needs of an order and nothing of its execution:

- `Order`: one parsed order - its `seq`, the `kind` (None: the session gets no access, `reason` says why), the
  `source` with the record (`subscription_id`) or token file (`file`) it names, the wait (`until`, `choice`) and the
  cause: the reason and - for a session that ran on an access before - what it ran on, why it leaves it and until
  when that is used up (`former`, `why`, `former_until` of `cause.former`; ADR-818 section 6: the fields the
  continuation sentence of `model.fallback` is rendered from, and nothing else). `label` is the access label of
  `model.access` (`subscription`, `api_key`, `operator`, `platform`), `entry` the name of the pool entry of a
  subscription of the organization (`sub-<record ID>`, or the name of a token file an older hub orders).
- `parse(value)`: the order of a verified hub answer; the hub is untrusted, so every field the runner uses is checked
  and anything else raises `ValueError` (a malformed session entry fails the reconcile step, a malformed registration
  answer is retried). Fields the runner does not use are read past: a later hub may add some.
- `obeys(desired)`: the hub decides the model access (`subscriptions.api >= 6`). Towards such a hub the runner starts,
  resumes and renews a session only on what its order names, and a session without an order gets no access
  (`MISSING`). Towards an older hub, and for a session whose entry carries no order, it starts and resumes no session
  on a model access at all - it has no resolution of its own any more (ADR-818 section 7; section 14, step 5) - and
  a session that already runs keeps what its gateway holds.
- `remember` / `remembered`: the order of a child session from the registration answer of its `subagent.request`
  (`child_access`): the child starts before the next device state lists it. Kept in memory per daemon, and only as
  long as it is the child's order: once the device state lists the child, its entry there counts and the remembered
  one is dropped (`forget`), and so is the one of a child whose operation ended without a live session (`drop`).
  Neither is left behind to be opened: `records` names the record of every remembered order. With the order the
  answer names the model the hub decided it for and whether that is a required model (`child_model`: `ChildModel`,
  `parse_model`, `remembered_model`, `model_pref`) - the request's or the one the hub put in its place (ADR-1882
  amendment of 2026-12-23), else the one of the task owner's setting for subagents (ADR-1032;
  `ChildModel.from_setting`, `setting_failure`), else the task's, else the owner's default -, kept and dropped with
  the order: the child starts on that model, as a required one where the hub says so, also when its request named
  another (`subagents.controller.child_desired`).
- `Memory.refusals`: the orders of a start or resume the runner's own check refused (`Refusal`: the refused `seq`,
  how many so far, when), so the next try takes the hub's next order without anything waiting for it
  (`model.ordered.attempt`).
- `records(context, desired)`: the further subscriptions the orders name - with the records live sessions are bound
  to the only shared records the pool opens (`model.operator.refresh_shared`, ADR-090 section 3 as amended).
- `refused(env, conn, ...)` and `observed(env, conn, ...)`: the outbox items `access_refused` (once per order of a
  session; marked as reported only once the item is stored, `unreported` for a transaction that did not commit) and
  `access_observation`, only towards a hub that decides.
- `provisioned` / `version_at`: the version of the further subscription record each session's gateway holds, since
  when, and the one of the same record before it (`Memory.versions`), so that a `401`, `403` or `402` names the
  version the gateway held when the guest journaled the answer (`record_version`, ADR-818 section 6, amendment
  2026-12-14). The device measures and reports it; the hub judges the refusal by it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agent_runner.model import policy

API = 6
"""`subscriptions.api` of a hub that decides the model access of every session (ADR-818 section 5)."""
FEATURE = "model.access_order"
MISSING = "access_order_missing"
"""The session failure reason of a session the hub sent no order for (ADR-818 section 7)."""
UNAVAILABLE = "model_access_unavailable"
"""The reason of an order that names no access because none exists."""
KINDS = ("subscription", "api_key", "platform")
OWN, SHARED, FILE = "own", "shared", "file"
OPERATOR = "operator"
LABELS = frozenset({"subscription", "api_key", OPERATOR, "platform"})
"""The access labels `cause.former.access` names (`contracts/common.json#/$defs/access_former`)."""
EXHAUSTED, REMOVED = "exhausted", "removed"
WHYS = frozenset({EXHAUSTED, REMOVED, "unusable", "released", "model"})
"""Why a session leaves the access it ran on (`cause.former.why`): used up until a time, the owner's record removed,
not usable, free again, or not covering the session's model."""
SHARED_PREFIX = "sub-"
NOT_RELEASED, SEALED_USE, RECORD_INVALID = "not_released", "sealed_use", "record_invalid"
TOKEN_EXPIRED, UNREADABLE, ABSENT = "token_expired", "unreadable", "missing"
ORDER_INVALID, MODEL_NOT_SERVED, LOGS_READ = "order_invalid", "model_not_served", "logs_read"
"""The reasons of `access_refused` (`contracts/outbox/objects.json#/$defs/body_access_refused`); `logs_read`: an order
outside the permitted provider families (DFX access, a family without a direct path) for a task that has read
production logs (ADR-775 section 3 as amended on 2026-12-23, `model.ordered.outside`)."""
STATUSES = frozenset({401, 403, 429, 402})
GATEWAY_REFUSAL = "gateway_refusal"
"""The field of a usage record the gateway answered itself (its turn gate, its budget, a missing credential, a model
off the allow-list, a provider it could not reach; guest change OWN-REFUSAL): its status is no answer of the
provider."""
WAIT_API = 4
"""`model_fallback.api` of a hub that takes `retry_after` of a `429` in `access_observation` (FIX-02, 2026-12-11)."""
MODEL_NOT_IN_PLAN = "model_not_in_plan"
ATTRIBUTE = "model_orders"
MAX_CHILDREN = 512
"""Orders of children kept from registration answers; the oldest goes first (a child whose start never came)."""
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_REASON_RE = re.compile(r"^[a-z][a-z_]{0,63}$")
_TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")


@dataclass(frozen=True)
class Order:
    """One access order (module docstring)."""

    seq: int
    kind: str | None
    source: str | None = None
    subscription_id: str | None = None
    file: str | None = None
    until: float | None = None
    """The end of the wait (wall time), None when the session does not wait."""
    choice: bool = False
    reason: str | None = None
    former: str | None = None
    """The access label the session ran on before this order (`cause.former.access`), None for a first order."""
    why: str | None = None
    """Why the session leaves it (`cause.former.why`, `WHYS`)."""
    former_until: float | None = None
    """Until when the former access is used up (wall time; only with `why` `exhausted`)."""
    since: float | None = None
    """Since when a subagent waits without an access for the order's `reason` (`cause.since`, wall time): the hub keeps
    it over its renewals of the order. None for every other order, and from a hub that does not name it."""

    @property
    def unserved(self) -> bool:
        """The order names no access and waits: nothing serves the session now, and the hub looks again."""
        return self.kind is None and self.until is not None

    @property
    def missing(self) -> bool:
        """The session waits for an access that does not exist (a deleted credential, a refused sign-in), not for one
        that is used up: the end of the order is only the time of the hub's next look (ADR-4686)."""
        return self.unserved and self.reason == UNAVAILABLE

    @property
    def label(self) -> str | None:
        """The access label of the order: `operator` for a subscription of the organization, else its kind."""
        return OPERATOR if self.source in (SHARED, FILE) else self.kind

    @property
    def entry(self) -> str | None:
        """The pool entry the order names, None for any other access."""
        if self.source == SHARED:
            return f"{SHARED_PREFIX}{self.subscription_id}"
        return self.file if self.source == FILE else None


def _time(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _wait(value: object) -> tuple[float | None, bool]:
    if value is None:
        return None, False
    until = value.get("until") if isinstance(value, Mapping) else None
    choice = value.get("dfx_choice") if isinstance(value, Mapping) else None
    if not isinstance(until, str) or not _TIME_RE.fullmatch(until) or not isinstance(choice, bool):
        raise ValueError("access")
    return _time(until), choice


def _former(value: object) -> tuple[str | None, str | None, float | None]:
    """`(access, why, until)` of `cause.former`: what the session ran on before the order (None without one)."""
    if value is None:
        return None, None, None
    found = value if isinstance(value, Mapping) else {}
    label, why, until = found.get("access"), found.get("why"), found.get("until", "")
    timed = until is None or (isinstance(until, str) and _TIME_RE.fullmatch(until) is not None)
    if label not in LABELS or why not in WHYS or not timed or (until is not None and why != EXHAUSTED):
        raise ValueError("access")
    return label, why, None if until is None else _time(until)


def _since(value: object) -> float | None:
    """`cause.since`, None without one."""
    if value is None:
        return None
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        raise ValueError("access")
    return _time(value)


def _named(source: object, data: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """`(subscription_id, file)` of a subscription order by its source."""
    record, name = data.get("subscription_id"), data.get("file")
    if source == OWN:
        return None, None
    if source == SHARED and isinstance(record, str) and _UUID_RE.fullmatch(record):
        return record, None
    if source == FILE and isinstance(name, str) and _FILE_RE.fullmatch(name) and not name.startswith(SHARED_PREFIX):
        return None, name
    raise ValueError("access")


def parse(value: object) -> Order:
    """The order of a hub answer (module docstring); `ValueError` for anything the contract does not allow in the
    fields the runner uses."""
    if not isinstance(value, Mapping):
        raise ValueError("access")
    seq, kind, source, cause = value.get("seq"), value.get("kind"), value.get("source"), value.get("cause")
    reason = cause.get("reason") if isinstance(cause, Mapping) else ""  # no cause: no order of the contract
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1 or (kind is not None and kind not in KINDS):
        raise ValueError("access")
    if reason is not None and (not isinstance(reason, str) or not _REASON_RE.fullmatch(reason)):
        raise ValueError("access")
    until, choice = _wait(value.get("wait"))
    former = _former(cause.get("former") if isinstance(cause, Mapping) else None)
    since = _since(cause.get("since") if isinstance(cause, Mapping) else None)
    record = name = None
    if kind == "subscription":
        record, name = _named(source, value)
    elif (kind, source) not in (("api_key", OWN), ("platform", None), (None, None)):
        raise ValueError("access")
    return Order(seq, kind, source, record, name, until, choice, reason, *former, since=since)


def obeys(desired: Mapping[str, Any] | None) -> bool:
    """The hub of this desired state decides the model access of every session (module docstring)."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= API


@dataclass(frozen=True)
class ChildModel:
    """The model the hub decided the access of a child session for (`child_model` of the registration answer of its
    `subagent.request`, next to `child_access`): `model_id` - the model the request named or the one the hub put in its
    place (the base's model of Review 2, ADR-1882 amendment of 2026-12-23; the child starts on this one, not on the
    request's), else the one of the task owner's setting for subagents (ADR-1032 section 2), else the task's, else
    the owner's default; None when none of them names one that still runs (the child then starts on its program's
    default, also when its request named a model) - and whether it is a required model (the request's, the
    setting's and the task's are, ADR-641 section 2). `from_setting`: the hub named the model as the one of the task
    owner's setting for subagents (`source` `subagent_setting`, ADR-1032 section 3) - a required model like the
    others, and what the failure of the child's request says when no access serves it (`setting_failure`)."""

    model_id: str | None
    required: bool
    from_setting: bool = False


SUBAGENT_SETTING = "subagent_setting"
"""`source` of `child_model`: the model of the task owner's setting for subagents (the only source the hub names)."""
MODEL_REASONS = frozenset({UNAVAILABLE, "model_quota_exhausted", "combination_unavailable"})
"""The session failure reasons of a start without a model access the hub's order names (ADR-818 section 5);
`combination_unavailable`: the task is pinned to a combination of agent program and provider family whose access
does not serve the model (ADR-1027)."""
SETTING_FAILURE = (
    "The subagent did not start ({reason}): its model {model} comes from the personal setting for subagents of the"
    " task's owner, and no model access of the owner serves that model now. It was not started on another model."
    " Request the subagent again with an explicit model_id, or the owner changes the setting (web: Model access,"
    " Subagents; agent tool: agent-platform settings set --subagent-model <model-id|default>)."
)
"""The sentence of a failed `subagent.request` whose child took the subagent setting's model (ADR-1032 section 3)."""


def parse_model(value: object) -> ChildModel:
    """`child_model` of a registration answer; `ValueError` for anything the contract does not allow. A `source`
    other than `subagent_setting` is read past (a later hub may name more)."""
    found = value if isinstance(value, Mapping) else {}
    model, required = found.get("model_id", ""), found.get("required")
    if not isinstance(required, bool) or not (model is None or isinstance(model, str)):
        raise ValueError("model")
    if model is not None and not _MODEL_RE.fullmatch(model):
        raise ValueError("model")
    return ChildModel(model, required, found.get("source") == SUBAGENT_SETTING)


def setting_failure(decided: ChildModel | None, order: Order | None, state: str | None) -> str | None:
    """The sentence for the parent of a child that took the subagent setting's model (`decided`, as the hub named it)
    and whose start ended `failed` (`state`) on an order that names no access for lack of one (`order`: the hub's
    reason, `MODEL_REASONS`); None for every other child, order and end. It reports what the hub named and what
    happened, nothing else."""
    if decided is None or not decided.from_setting or state != "failed":
        return None
    if order is None or order.kind is not None or order.reason not in MODEL_REASONS:
        return None
    return SETTING_FAILURE.format(reason=order.reason, model=decided.model_id)


def listed_setting_failure(entry: Mapping[str, Any] | None) -> str | None:
    """The same sentence for the parent of a child the hub placed on another device: `setting_failure` of the child's
    entry in `remote_children` of the device state - the model of the task owner's setting for subagents and the
    reason the child failed with for lack of a model access (`MODEL_REASONS`), as the hub names them (ADR-1032 section
    3). None for an entry without it or with anything else in it: this device adds nothing of its own."""
    found = None if entry is None else entry.get("setting_failure")
    if not isinstance(found, Mapping):
        return None
    model, reason = found.get("model_id"), found.get("reason")
    if not (isinstance(model, str) and model) or reason not in MODEL_REASONS:
        return None
    return SETTING_FAILURE.format(reason=reason, model=model)


def model_pref(decided: ChildModel | None, fallback: str | None) -> tuple[str | None, bool]:
    """`(model_id_pref, model_required)` of a child the device state does not list (yet): the model the hub decided
    its access for and whether it is required (`decided`), so the child runs the model of its task owner's setting
    for subagents (ADR-1032 section 2), else the task's model, as a required model also when its request named none
    (ADR-641 section 2). An answer that names no model counts as it is: the default of the child's program, never
    required (rule E-76, ADR-1027 amendment of 2026-12-29). Only without an answer (`decided` None: an older hub, a
    forgotten one) `fallback` as a preference."""
    if decided is None:
        return fallback, False
    return decided.model_id, decided.required and decided.model_id is not None


@dataclass(frozen=True)
class Refusal:
    """The last order of a start or resume the runner's own check refused: its `seq`, the refused orders of that
    start or resume so far (`tries`) and the time of the refusal (the daemon's clock)."""

    seq: int
    tries: int
    at: float


@dataclass(frozen=True)
class Version:
    """The version of the further subscription record (`entry`, `sub-<record ID>`) a session's gateway holds, since
    when (`since`, the wall time of the provisioning that put it there) and the version of the same record it held
    before and since when (`former`, `former_since`; None: none of that record)."""

    entry: str
    version: int
    since: float
    former: int | None = None
    former_since: float | None = None


@dataclass
class Memory:
    """Per daemon: the orders of child sessions from their registration answers and the models those orders were
    decided for (`models`, kept and dropped with them), the refusals already reported (session ID -> `seq`), the
    `seq` of the order each session's gateway was last provisioned under, the record version it holds (`Version`, a
    further subscription only) and the refused orders of the starts and resumes that take the hub's next one
    (`Refusal`)."""

    children: dict[str, Order | None] = field(default_factory=dict)
    models: dict[str, ChildModel] = field(default_factory=dict)
    reported: dict[str, int] = field(default_factory=dict)
    held: dict[str, int] = field(default_factory=dict)
    refusals: dict[str, Refusal] = field(default_factory=dict)
    versions: dict[str, Version] = field(default_factory=dict)
    cpus: dict[str, int] = field(default_factory=dict)
    """The size of a new VM the registration answer named for a child (`child_vm_cpus`, ADR-1085)."""
    programs: dict[str, tuple[str, Any]] = field(default_factory=dict)
    """The agent program the registration answer named for a child, with the hub's decision for it (`child_program`,
    ADR-1027; a `sessions.desired.Program`)."""
    compact_tokens: dict[str, int] = field(default_factory=dict)
    """A child's number for an earlier compaction from its registration answer (`child_compact_tokens`, ADR-5798)."""


def memory(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Memory):
        return found
    created = Memory()
    setattr(context, ATTRIBUTE, created)
    return created


def remember(context: Any, session_id: str, order: Order | None, model: ChildModel | None = None) -> None:
    """Keep the order the registration answer named for a child (None: the hub made no decision) and the model it
    was decided for (`model`, None: the answer named none)."""
    if context is None:
        return
    found = memory(context)
    children, models = found.children, found.models
    children.pop(session_id, None)
    children[session_id] = order
    models.pop(session_id, None)
    if model is not None:
        models[session_id] = model
    while len(children) > MAX_CHILDREN:
        models.pop(next(iter(children)), None)
        del children[next(iter(children))]


def remember_cpus(context: Any, session_id: str, cpus: int) -> None:
    """Keep the size of a new VM the registration answer named for a child (`child_vm_cpus`, ADR-1085): the child
    starts before a device state lists it with its `vm_cpus`. Bounded like the orders (`MAX_CHILDREN`)."""
    if context is None:
        return
    found = memory(context).cpus
    found.pop(session_id, None)
    found[session_id] = cpus
    while len(found) > MAX_CHILDREN:
        del found[next(iter(found))]


def remembered_cpus(context: Any, session_id: str) -> int | None:
    """The size of a new VM a registration answer named for the child, None without one."""
    return None if context is None else memory(context).cpus.get(session_id)


def remember_program(context: Any, session_id: str, program: tuple[str, Any]) -> None:
    """Keep the agent program the registration answer named for a child (`child_program`, ADR-1027), as
    `remember_cpus` keeps its size: the child starts before a device state lists it with its program."""
    if context is None:
        return
    found = memory(context).programs
    found.pop(session_id, None)
    found[session_id] = program
    while len(found) > MAX_CHILDREN:
        del found[next(iter(found))]


def remembered_program(context: Any, session_id: str) -> tuple[str, Any] | None:
    """The agent program a registration answer named for the child, None without one: the first program."""
    return None if context is None else memory(context).programs.get(session_id)


def remember_compact_tokens(context: Any, session_id: str, tokens: int) -> None:
    """Keep the number for an earlier compaction of a child from its registration answer (`child_compact_tokens`,
    ADR-5798), as `remember_cpus` keeps its size."""
    if context is None:
        return
    found = memory(context).compact_tokens
    found.pop(session_id, None)
    found[session_id] = tokens
    while len(found) > MAX_CHILDREN:
        del found[next(iter(found))]


def remembered_compact_tokens(context: Any, session_id: str) -> int | None:
    """What `remember_compact_tokens` kept for the child, None without it."""
    return None if context is None else memory(context).compact_tokens.get(session_id)


def remembered(context: Any, session_id: str) -> Order | None:
    """The order a registration answer named for the child, None without one."""
    return None if context is None else memory(context).children.get(session_id)


def remembered_model(context: Any, session_id: str) -> ChildModel | None:
    """The model a registration answer named for the child (`ChildModel`), None without one."""
    return None if context is None else memory(context).models.get(session_id)


def drop(context: Any, session_id: str) -> None:
    """Drop the order a registration answer named for a child, and its model: its operation ended and no session of
    it lives (`operations.pipeline`), so no start will take it."""
    if context is not None:
        memory(context).children.pop(session_id, None)
        memory(context).models.pop(session_id, None)
        memory(context).cpus.pop(session_id, None)
        memory(context).programs.pop(session_id, None)
        memory(context).compact_tokens.pop(session_id, None)


def _entries(desired: Mapping[str, Any] | None) -> set[str]:
    """The sessions the device state lists, with an order or without one."""
    entries = None if desired is None else desired.get("sessions")
    found = entries if isinstance(entries, list) else []
    named = [item.get("session_id") for item in found if isinstance(item, Mapping)]
    return {session for session in named if isinstance(session, str)}


def forget(context: Any, keep: set[str], desired: Mapping[str, Any] | None = None) -> None:
    """Drop what is kept for sessions that are no longer live, and the order of a child that is no longer the
    child's order: the one of a child the device state `desired` lists - its entry there counts from then on -, and
    the one of a child whose gateway was provisioned under an order (`held`) and that ended. Between its registration
    answer and its start no session row exists yet, so "not live" alone does not mean "ended" there: the order of a
    child whose operation ended without a session is dropped by the operation (`drop`), and `MAX_CHILDREN` bounds
    whatever else a start that never comes leaves behind."""
    found = memory(context)
    listed_now = _entries(desired)
    ended = {session for session in found.held if session not in keep}
    for stale in [session for session in found.children if session in listed_now or session in ended]:
        del found.children[stale]
        found.models.pop(stale, None)
    # the size of a child's new VM (ADR-1085, kept until the device state lists the child): the listed entry's
    # `vm_cpus` counts from then on, and a child that ended starts no VM any more; its agent program (ADR-1027)
    # and the tokens of its compaction (ADR-5798) alike
    for kept_child in (found.cpus, found.programs, found.compact_tokens):
        for stale in [session for session in kept_child if session in listed_now or session in ended]:
            del kept_child[stale]
    for kept in (found.reported, found.held, found.refusals, found.versions):
        for stale in [session for session in kept if session not in keep]:
            del kept[stale]


def listed(desired: Mapping[str, Any] | None) -> dict[str, Order]:
    """Session ID -> the order of each session entry of the desired state that carries a well-formed one."""
    found: dict[str, Order] = {}
    entries = None if desired is None else desired.get("sessions")
    for item in entries if isinstance(entries, list) else []:
        session = item.get("session_id") if isinstance(item, Mapping) else None
        if isinstance(session, str) and item.get("access") is not None:
            try:
                found[session] = parse(item["access"])
            except ValueError:
                continue
    return found


def records(context: Any, desired: Mapping[str, Any] | None) -> frozenset[str]:
    """The record IDs of the further subscriptions an order of this device names (module docstring)."""
    orders = [*listed(desired).values(), *(order for order in memory(context).children.values() if order is not None)]
    return frozenset(order.subscription_id for order in orders if order.subscription_id is not None)


async def refused(env: Any, conn: Any, session_id: str, seq: int, reason: str) -> bool:
    """The outbox item `access_refused` for the order `seq` of a session, once per order; False when it was reported
    already or the hub does not decide. The order counts as reported only once the item is stored: an enqueue that
    fails leaves it unreported, so the next check of the same order reports it - the hub decides again only on that
    item. The caller whose transaction does not commit takes the mark back (`unreported`)."""
    if env.context is None or not obeys(env.desired):
        return False
    found = memory(env.context)
    if found.reported.get(session_id) == seq:
        return False
    await env.outbox.enqueue(conn, "access_refused", {"session_id": session_id, "seq": seq, "reason": reason})
    found.reported[session_id] = seq
    return True


def unreported(context: Any, session_id: str, seq: int) -> None:
    """Take back that the order `seq` of a session was reported (`refused`): the transaction its item was enqueued
    in did not commit, so the hub will never get it. A newer order's mark is left alone."""
    found = memory(context)
    if found.reported.get(session_id) == seq:
        del found.reported[session_id]


def observation(
    session_id: str,
    seq: int,
    record: Mapping[str, Any],
    at: str,
    *,
    wait: bool = False,
    version: int | None = None,
) -> dict[str, Any] | None:
    """The body of `access_observation` for one answer of the provider (`status`, `refusal` and `model` of the
    gateway's usage record), None for an answer that is no fact about the access - also for every answer the gateway
    gave itself (`GATEWAY_REFUSAL`): its `403` outside a confirmed turn or its `429` of the daily budget says nothing
    about the provider's access. With `wait` (a hub that takes it, `WAIT_API`) a `429` carries the provider's
    `Retry-After` of the record (`retry_after`, FIX-02 amendment 2026-12-11): the hub decides from it whether the access
    is used up. A `401`, `403` or `402` carries `version`, the record version the gateway held (`record_version`,
    `version_at`; ADR-818 section 6, amendment 2026-12-14): the hub judges the refusal by it."""
    if record.get(GATEWAY_REFUSAL) is True:
        return None
    status, refusal, model = record.get("status"), record.get("refusal"), record.get("model")
    body: dict[str, Any] = {"session_id": session_id, "seq": seq, "at": at}
    if refusal == MODEL_NOT_IN_PLAN:
        if not isinstance(model, str) or not _MODEL_RE.fullmatch(model):
            return None
        return {**body, "status": MODEL_NOT_IN_PLAN, "model": model}
    if isinstance(status, bool) or not isinstance(status, int) or status not in STATUSES:
        return None
    body["status"] = str(status)
    seconds = record.get("retry_after")
    # the contract takes the provider's wait with the status `429` only: relayed as it came, never judged here
    if wait and body["status"] == "429" and isinstance(seconds, int) and not isinstance(seconds, bool) and seconds >= 0:
        body["retry_after"] = seconds
    if version is not None and body["status"] in REFUSALS:
        body["record_version"] = version
    return body


REFUSALS = frozenset({"401", "403", "402"})
"""The statuses whose observation carries the record version the gateway held (`record_version`)."""
VERSION_API = 5
"""`model_fallback.api` of a hub that takes `record_version` in `access_observation` (ADR-818 section 6, amendment
2026-12-14)."""
MAX_VERSION = 2**31 - 1
"""The highest record version the contract takes (the hub's `integer` column)."""


def provisioned(context: Any, session_id: str, operator: tuple[str, tuple[int, ...]] | None, at: float) -> None:
    """The gateway of a session was provisioned at `at` (wall time) from the pool entry `operator` (name and identity
    of `model.access.Stamp.operator`, None: no entry of the pool): for a further subscription (`sub-<record ID>`,
    whose identity carries the record version, `model.operator`) the version it holds now is kept with the version of
    the same record it held before (`Version`); for any other access nothing is kept. A provisioning of the version
    it holds already changes nothing: the gateway held that version all along."""
    found = memory(context).versions
    name, identity = operator if operator is not None else ("", ())
    version = identity[2] if len(identity) > 2 else 0
    if not name.startswith(SHARED_PREFIX) or not 1 <= version <= MAX_VERSION:
        found.pop(session_id, None)
        return
    held = found.get(session_id)
    if held is None or held.entry != name:
        found[session_id] = Version(name, version, at)
    elif held.version != version:
        found[session_id] = Version(name, version, at, held.version, held.since)


def version_at(context: Any, session_id: str, at: float) -> int | None:
    """The record version the session's gateway held at `at` (wall time): the one it holds now when it got that at
    `at` or before, else the one of the same record it held before when it got that one at `at` or before
    (`Version.former`); None for a gateway that holds no further subscription, or none known at that time. A
    measurement of what the gateway held, nothing judged."""
    held = memory(context).versions.get(session_id)
    if held is None:
        return None
    if at >= held.since:
        return held.version
    return held.former if held.former_since is not None and at >= held.former_since else None


async def observed(env: Any, conn: Any, session_id: str, record: Mapping[str, Any], at: str) -> bool:
    """The outbox item `access_observation` for a usage record of a session's gateway: what the provider answered on
    the access of the order the gateway holds. The runner marks nothing and moves nothing (ADR-818 section 6). Towards
    a hub that takes it (`VERSION_API`) a refusal names the record version the gateway held at the record's time
    (`version_at`). False when the record is no such fact, the hub does not decide or the gateway holds no order."""
    seq = None if env.context is None else memory(env.context).held.get(session_id)
    if not obeys(env.desired) or seq is None:
        return False
    stamp = at if _TIME_RE.fullmatch(at) else env.at()
    version = version_at(env.context, session_id, _time(stamp)) if policy.api(env.desired, VERSION_API) else None
    body = observation(session_id, seq, record, stamp, wait=policy.api(env.desired, WAIT_API), version=version)
    if body is None:
        return False
    await env.outbox.enqueue(conn, "access_observation", body)
    return True
