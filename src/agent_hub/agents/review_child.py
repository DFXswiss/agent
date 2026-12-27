"""The review subagent of the second program for a task of the first program (ADR-1882 section 4; rule E-76).

ADR-1027 section 6 pins every session of a task to the task's combination: a subagent runs the task's program, family
and access kind, unless the hub chose the task's program and chooses another one for the subagent (section 5,
`agent_hub.agents.choice.for_child`, whose combination `pin` stores too). ADR-1882 makes one narrow exception, for
Review 2 only: once a base's preferred Review 2 model is in
effect (`agent_hub.automerge.rules.policy.in_effect`: the release accepts its program, `agent_hub.agents.acceptance`,
and every device the hub gives gate work takes the decision, ADR-1932 section 2), a `subagent.request` of a session
of a first-program task that asks for exactly that model with the rights profile `review` gets a child that runs the
second program with its own combination (`hub.session_combination`), while the task and every other session of it
keep the task's pin.

`decide` (check H4b of `agent_hub.operations.register`, before any child or device) answers, for such a request:

- None - not such a request: the profile is not `review`, it names no model or a model that is no base's preferred
  Review 2 model, that model is not in effect - the release does not accept its program, or a device the hub gives
  gate work does not take the decision (ADR-1932 section 2 as amended on 2026-12-22,
  `agent_hub.automerge.rules.policy.in_effect`; then the hub
  decides the base's `review2_model` for Review 2, `policy.decide`, and the request takes the ordinary path, which
  refuses a model outside the task's pin) -, the switch `multi_agent` is off, or the task runs the preferred model's
  program itself and its access is usable: the reviewer is then an ordinary subagent of the task on the model it names;
- a `Fallback` (ADR-1882 amendment of 2026-12-23, `agent_hub.agents.review2_fallback`) - such a request whose
  preferred model cannot be used for the task: neither the task's organization holds
  a subscription of the family nor the task owner an own record of it (`openai_subscription`, else `openai_api_key`),
  the reviewer's subscription is used up, or a reviewer of the program for the task failed before it worked. The
  registration then starts the reviewer on the base's `review2_model` with the task's own pin (ADR-1027 decision 6
  holds: the child runs the task's program), and that Review 2 counts. Before that amendment such a request was
  refused with `combination_unavailable`, and no Review 2 of the base could count. A task that has read production
  logs is no reason (ADR-775 section 3 as amended on 2026-12-23: every family of `FAMILY_OF` is one of
  `combinations.LOG_PROVIDERS`; the first and the second agent program's provider families are treated
  alike): the reviewer of the second program runs for it as for any task, and the reason `logs_read` is no longer
  decided - the rows that name it stay, read as before (`review2_fallback.LOGS`). A task that runs the preferred
  model's program itself falls back for the same reasons, judged for the access kind the task keeps; its pin does not
  allow the base's model, so the `Fallback` carries the reviewer's own combination of the first program (`_first`);
- that combination of the first program for a reviewer of such a task that asks for a base's `review2_model` itself, as
  the hub tells it to where nobody holds a record of the family or no program is accepted (`base_models`);
- the `Combination` of the child: the program, its family and the access kind - the subscription where the task's
  organization holds one of the family (ADR-1882 as amended on 2026-12-21: the organization's `openai_subscription`,
  held like its Claude subscriptions, ADR-1892) - for an admin's private organization also where an organization it
  is served for holds one (ADR-1907, while the switch `admin_private_accesses` is on) - or the owner holds an own one,
  else the owner's API key.

The child is otherwise an ordinary subagent of the task (`agent_hub.operations.children.create_child`): its session's
`requested_model` is the model, the hub records it (`session.model_id`), and the review record names it (KONZEPT E-80,
`agent_runner.github.a38_models`). `pin` writes its combination in the same transaction; every place that decides for a
session reads it before the task's pin (`SESSION_PIN`): the access decision and the quota keys
(`agent_hub.models.access`, `agent_hub.models.limits`), the device state (`agent_hub.sessions.device_state`), the relay
(`agent_hub.central.relay`), the outside claims of production logs (`agent_hub.loki.service`), and the placement of the
child, which goes only to another device than its parent's that announces the program's runtime and `capacity.move`
(`agent_hub.operations.placement.device_for`, ADR-1882 amendment of 2026-12-21).
The child sees only what its parent hands it in the prompt and what its `review` profile reads: its operations are
bounded by that profile exactly like those of a first-program review subagent, with no scope of its own (ADR-1882 as
amended on 2026-12-23: the first and the second agent program's provider families are treated alike; the
former `SCOPE` and `out_of_scope` are removed); it opens no
record of
the parent's family and copies no credential: its access is the organization's subscription of the family, else the
owner's own record of it, opened like that of any session of the program (`agent_hub.models.access.org_program_step`,
`program_step`).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cache
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, review2_fallback
from agent_hub.agents.combinations import Combination
from agent_hub.agents.review2_fallback import Fallback
from agent_hub.device.features import PROGRAM_RECORDS
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, Switches

Connection = psycopg.Connection[Any]
PROFILE = "review"
"""The rights profile of a review subagent (`agent_hub.profiles.model.ROLE_CLASSES`)."""
FAMILY_OF = {combinations.CODEX: combinations.OPENAI}
"""The provider family of each program a preferred Review 2 model may name (`agent_hub.automerge.rules.policy.
PREFERRED_PROGRAMS`, the runner's `agent_runner.github.approval_policy.PREFERRED_PROGRAMS`). Each is one of
`combinations.LOG_PROVIDERS`, which `tests/platform/test_log_providers.py::
test_every_preferred_review_2_program_has_a_permitted_family` keeps so: a reviewer of a family outside the list would
need the check of production logs back before it could be named here (ADR-775 section 3)."""
SESSION_PIN = " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id"
"""The own combination of a session `s` as `sc` (module docstring): read before the task's pin."""


@dataclass(frozen=True)
class Refused:
    """A review request the hub refuses (module docstring): `combination_unavailable` with its `detail`."""

    detail: str


CREDENTIAL = combinations.CREDENTIAL


_PREFERRED: dict[int, dict[str, tuple[str, str]]] = {}
"""The preferred Review 2 models of the shipped policy with their programs and their bases' `review2_model`, per
shipped policy (`preferred_of`)."""


def preferred_of(model: str) -> tuple[str, str] | None:
    """`(program, fallback)` of `model` when it is the preferred Review 2 model of a base of the shipped policy - its
    program and the base's `review2_model`, the model of a fallback (`agent_hub.agents.review2_fallback`) -, else None.
    The map is read once per shipped policy (a fact of the release, ADR-1191: no request parses the policy again); a
    policy that does not load names none."""
    return _preferred_map().get(model)


def preferred_models() -> dict[str, tuple[str, str]]:
    """Every preferred Review 2 model of the shipped policy with `(program, fallback)` (`preferred_of`), read once per
    shipped policy."""
    return dict(_preferred_map())


def _preferred_map() -> dict[str, tuple[str, str]]:
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    key = id(policy.SHIPPED)
    found = _PREFERRED.get(key)
    if found is None:
        try:
            bases = list(policy.load().rule.bases.values())
        except ValueError:
            bases = []
        found = {
            base.review2_preferred: (base.review2_program, base.review2_model)
            for base in bases
            if base.review2_preferred is not None
            and base.review2_program is not None
            and base.review2_model is not None
        }
        _PREFERRED.clear()  # one release has one map: a test's other policy replaces it
        _PREFERRED[key] = found
    return found


def base_models() -> frozenset[str]:
    """The `review2_model` of every base that names a preferred one too: what Review 2 runs on instead of it
    (`preferred_of`)."""
    return frozenset(model for _program, model in _preferred_map().values())


def _named(connection: Connection, owner: UUID, held: Combination | None, model: str) -> Combination | None:
    """The own combination of a reviewer that asks for a base's `review2_model` itself beside a task of another program
    (`_first`); None for every other model and for a first-program task, whose pin allows it."""
    if held is None or held.program not in FAMILY_OF or model not in base_models():
        return None
    return _first(connection, owner, held)


def _first(connection: Connection, owner: UUID, held: Combination) -> Combination | None:
    """The own combination of a reviewer on a base's `review2_model` for a task pinned to `held` of another program: the
    first program with the access kind of the task - an own API key only while the owner holds one, else a subscription,
    whose access decision applies its crossing rule. Never DFX access: a task on a subscription or an own key does not
    turn into a paid one."""
    from agent_hub.models import access  # noqa: PLC0415 - the access module imports this package

    key = access.CREDENTIAL[combinations.API_KEY]
    own_key = held.kind == combinations.API_KEY and access.has_record(connection, owner, key)
    kind = combinations.API_KEY if own_key else combinations.SUBSCRIPTION
    return combinations.find(combinations.CLAUDE_CODE, combinations.CLAUDE, kind)


def preferred_program(model: str) -> str | None:
    """The program of `model` when it is the preferred Review 2 model of a base of the shipped policy, else None
    (`preferred_of`)."""
    found = preferred_of(model)
    return None if found is None else found[0]


def decide(
    connection: Connection,
    *,
    task_id: UUID,
    owner: UUID,
    held: Combination | None,
    profile: str | None,
    model: str | None,
    features: Switches,
    org: UUID | None = None,
    now: datetime | None = None,
) -> Combination | Fallback | None:
    """The decision for a `subagent.request` (module docstring); `held` is the task's effective pin, `org` the task's
    organization, whose subscription of the family comes first (`access.org_record`). Whenever the preferred model
    cannot be used for the task, the `Fallback` to the base's `review2_model` with its reason (ADR-1882 amendment of
    2026-12-23, `agent_hub.agents.review2_fallback`): nobody holds a record of the family, the reviewer's subscription
    is used up, or a reviewer of the program for the task failed before it worked within
    `review2_fallback.start_window` (`now`; None reads no failed reviewer). The placement adds `no_device`
    (`agent_hub.operations.register`). Production logs the task read are no reason (module docstring). A task that runs
    the preferred model's program itself is judged for its own access kind, and only its fallback, or a request of a
    base's `review2_model` (`_named`), gives the reviewer a combination of its own."""
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    found_preferred = None if model is None else preferred_of(model)
    if profile != PROFILE or model is None or not features.enabled(MULTI_AGENT):
        return None
    if found_preferred is None:
        return _named(connection, owner, held, model)
    program, base_model = found_preferred
    other = held is not None and held.program not in (combinations.CLAUDE_CODE, program)
    if other or not policy.in_effect(program) or program not in FAMILY_OF:
        return None
    own = held if held is not None and held.program == program else None  # the task runs the program itself
    admin_on = features.enabled(ADMIN_PRIVATE_ACCESSES)
    kind = None if own is None else own.kind
    found, reason = _access(
        connection, program, owner=owner, org=org, model=model, now=now, admin_on=admin_on, kind=kind
    )
    if reason is None and now is not None:
        failed = review2_fallback.start_failed(connection, task_id, program, model, now)
        reason = review2_fallback.START_FAILED if failed else None
    if reason is not None or found is None:
        return Fallback(
            model=base_model,
            preferred=model,
            program=program,
            reason=reason or review2_fallback.CREDENTIAL,
            combination=None if own is None else _first(connection, owner, own),
        )
    return found if own is None else None


def usable(
    connection: Connection, program: str, *, owner: UUID, org: UUID, model: str | None, now: datetime, admin_on: bool
) -> tuple[Combination | None, str | None]:
    """The access of a reviewer of `program` now, as its request decides it (`_access`; `model` None: a subagent whose
    program the hub chose, which a refusal of one model does not touch): the combination with the device
    feature it needs (`Combination.needs`), or None with the reason of the fallback (`quota`, `credential`). The next
    attempt of a refused reviewer asks it again (`agent_hub.sessions.child_retry`), because the records may have been
    used up since its request. `(None, None)` for a program without a family here, without a statement."""
    if program not in FAMILY_OF:
        return None, None
    return _access(connection, program, owner=owner, org=org, model=model, now=now, admin_on=admin_on)


def record_kinds(program: str) -> tuple[str | None, tuple[str, ...]]:
    """The records whose absence is the reason `credential` of `_access` for a reviewer of `program`: the kind the
    organization holds of the family's subscription (`access.org_record`), and the kinds of the owner's own records of
    the family - its subscription and its API key (`access.has_record`). The one source of that reason for the live read
    of `agent_hub.agents.review2_fallback.NO_ACCESS_OF_TASKS`."""
    family = FAMILY_OF[program]
    subscription = combinations.find(program, family, combinations.SUBSCRIPTION)
    api_key = combinations.find(program, family, combinations.API_KEY)
    org = None if subscription is None else subscription.credential_kind
    return org, tuple(item.credential_kind for item in (subscription, api_key) if item is not None)


def _access(
    connection: Connection,
    program: str,
    *,
    owner: UUID,
    org: UUID | None,
    model: str | None,
    now: datetime | None,
    admin_on: bool = False,
    kind: str | None = None,
) -> tuple[Combination | None, str | None]:
    """The combination the reviewer runs on and, when there is none it could use now, why (`decide`): in the order of
    the access walk of a session pinned to the family (`agent_hub.models.access._program_order`) - the organization's
    subscription of the family (`access.org_record`), else the owner's own subscription, both by the access decision's
    rule of a used-up subscription (`review2_fallback.quota_used_up`, only with `now`) - and else the owner's API key of
    the family, which is never used up. `credential` when neither the organization nor the owner holds a record of the
    family, `quota` when every subscription of it is used up and the owner holds no API key. A record the session
    cannot open now (the organization's on a device that does not hold its credential key, `access.org_released`) is
    the access decision's to judge when the reviewer starts: a reviewer that gets no access before it works fails
    (`model_quota_exhausted`, ADR-1882 amendment of 2026-12-21 point 7), and the parent's next request falls back with
    `start_failed`. For an admin's private organization the records of the organizations it is served for follow the
    organization's own in the walk's order - after it, by organization ID, before the owner's own record, an API key
    or the base model (ADR-1907: `shared.admin_orgs` without a device, the reading of the views, one
    `shared.admin_records`, which judges the volume bound again with the records and fails closed) - each by the same
    rule of a used-up subscription; they are read only when the
    organization's own record is missing or used up, and only while `admin_on` - the switch `admin_private_accesses`
    of the request's configuration - is on; nothing more is read while it is off.

    A further record counts while a device of the organization can run a session on it (`shared.takes_further`,
    ADR-1882), which is read once, and only when `org` holds a further record or is served for another organization.
    Then every record of an organization that holds further ones is judged at once (`review2_fallback.judged`): one that
    is used up or needs a login is passed over for another. The combination names the device feature (`needs`) when the
    primary record is not usable, so the reviewer goes only to a device that opens the further one. The reason is
    `quota` when a subscription is used up and `credential` when every one there is needs a login. Without such a
    device, and for an organization without a further record, only the primary one is judged, exactly as before.

    `kind`: only this access kind counts, for a reviewer that runs its task's own combination; None: both."""
    from agent_hub.models import access, limits  # noqa: PLC0415 - the access module imports this package
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach this package

    family = FAMILY_OF[program]
    subscription, api_key = (
        combinations.find(program, family, one) if kind in (None, one) else None
        for one in (combinations.SUBSCRIPTION, combinations.API_KEY)
    )
    record = (
        None
        if org is None or subscription is None
        else access.org_record(connection, org, subscription.credential_kind)
    )
    own = subscription is not None and access.has_record(connection, owner, subscription.credential_kind)
    key = api_key is not None and access.has_record(connection, owner, api_key.credential_kind)

    @cache
    def takes() -> bool:
        return org is not None and shared.takes_further(connection, org)

    def candidates() -> Iterator[tuple[UUID, UUID | None, tuple[UUID, ...]]]:
        """The holders of the family's subscriptions in the walk's order, lazily, each with its primary record and its
        further ones (while `takes`): the organization, then - for an admin's private organization, while `admin_on` -
        each organization it is served for by ID, read only when the organization's own are missing or not usable,
        then the owner's own (no record named)."""
        if subscription is not None and org is not None:
            more = shared.org_further(connection, org, subscription.credential_kind)
            if more and not takes():
                more = ()
            if record is not None or more:
                yield org, record, more
        if subscription is not None and org is not None:
            admin = shared.admin_orgs(connection, org, owner, on=admin_on)  # no statement while it is off
            if admin:
                # the records and the volume bound from one statement, failing closed (ADR-1907 section 7a)
                held = shared.admin_records(connection, org, admin, subscription.credential_kind)
                others = shared.admin_further(connection, org, admin, subscription.credential_kind) if takes() else {}
                for served in admin:  # in the walk's order (`admin_program_steps`)
                    if served in held or served in others:
                        yield UUID(served), held.get(served), others.get(served, ())
        if own:
            yield owner, None, ()

    usable = False
    for holder, primary, more in candidates():
        family_key = limits.own_key(holder, family)
        if more and now is not None:
            records = [*(() if primary is None else (primary,)), *more]
            free, used_up = review2_fallback.judged(connection, records, primary, family_key, model=model, now=now)
            if free:
                assert subscription is not None  # `candidates` names records of its kind only
                return subscription if primary in free else replace(subscription, needs=PROGRAM_RECORDS), None
            usable = usable or used_up
            continue
        usable = True
        keys = [family_key] if primary is None else [str(primary), family_key]
        if now is None or not review2_fallback.quota_used_up(
            connection, owner_ref=holder, keys=keys, family=family, model=model, now=now
        ):
            if primary is None and more:  # without a clock no limit is judged, but only a further record is there
                assert subscription is not None
                return replace(subscription, needs=PROGRAM_RECORDS), None
            return subscription, None
    if key:
        return api_key, None
    return None, review2_fallback.QUOTA if usable else review2_fallback.CREDENTIAL


def pin(connection: Connection, session: UUID, combination: Combination, model: str | None, now: datetime) -> None:
    """Write the child's own combination (`hub.session_combination`), once, in the transaction that creates it. `model`:
    the reviewer's preferred Review 2 model; None for a subagent that names no model and whose program the hub chose
    (`agent_hub.agents.choice.for_child`), which runs its program's default - the two kinds of rows differ only here."""
    connection.execute(
        "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s)",
        (session, combination.program, combination.family, combination.kind, model, now),
    )
