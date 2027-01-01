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
  refuses a model outside the task's pin) - or the switch `multi_agent` is off;
- a `Kept` - the task runs the preferred model's program itself and its access is usable: the reviewer is an ordinary
  subagent of the task on the model it names, without a stored combination of its own, but it goes only to the devices
  that open one of its usable accesses, at its first placement and at every next attempt
  (`agent_hub.sessions.child_retry`), as a reviewer with a combination of its own does. Where a child may run and
  whether it needs a stored combination are two questions;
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
  allow the base's model, so the `Fallback` carries the reviewer's own combination of the first program (`on_first`),
  with the devices that open a subscription of it;
- that combination of the first program for a reviewer of such a task that asks for a base's `review2_model` itself, as
  the hub tells it to where nobody holds a record of the family or no program is accepted (`base_models`);
- the `Combination` of the child: the program, its family and the access kind - the subscription where the owner holds
  one of the family, or the task's organization does (its `openai_subscription`, held like its first-program
  subscriptions, ADR-1892) - for an admin's private organization also where an organization it is served for holds one
  (ADR-1907, while the switch `admin_private_accesses` is on) - and the crossing rules allow the owner to use it, else
  the owner's API key.

The child is otherwise an ordinary subagent of the task (`agent_hub.operations.children.create_child`): its session's
`requested_model` is the model, the hub records it (`session.model_id`), and the review record names it (KONZEPT E-80,
`agent_runner.github.a38_models`). `pin` writes its combination in the same transaction; every place that decides for a
session reads it before the task's pin (`SESSION_PIN`): the access decision and the quota keys
(`agent_hub.models.access`, `agent_hub.models.limits`), the device state (`agent_hub.sessions.device_state`), the relay
(`agent_hub.central.relay`), the outside claims of production logs (`agent_hub.loki.service`), and the placement of the
child, which goes only to a device that announces the program's runtime, its parent's like any other
(`agent_hub.operations.placement.device_for`, ADR-1882, second amendment of 2026-12-29).
The child sees only what its parent hands it in the prompt and what its `review` profile reads: its operations are
bounded by that profile exactly like those of a first-program review subagent, with no scope of its own (ADR-1882 as
amended on 2026-12-23: the first and the second agent program's provider families are treated alike; the
former `SCOPE` and `out_of_scope` are removed); it opens no
record of
the parent's family and copies no credential: its access is the one the walk of every session gives it
(`agent_hub.models.access.walk`), opened like that of any session of the program.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cache, cached_property
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg

from agent_hub import subscription_kinds
from agent_hub.agents import combinations, review2_fallback
from agent_hub.agents.combinations import Combination
from agent_hub.agents.review2_fallback import Fallback
from agent_hub.device.features import OWN_RECORDS, PROGRAM_PERSONAL, PROGRAM_RECORDS, SUBAGENT_RETRY
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, Switches
from agent_hub.log.platform import PlatformState

if TYPE_CHECKING:  # its imports reach this package
    from agent_hub.subscriptions.opening import Machine, Opening, Reach
    from agent_hub.subscriptions.verdict import Where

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


NO_DEVICE = UUID(int=0)
"""The ID of no device: `load.other_structural` then asks about every device of the workgroup."""


@dataclass(frozen=True)
class Refused:
    """A review request the hub refuses (module docstring): `combination_unavailable` with its `detail`."""

    detail: str
    program: str | None = None
    """The implementer's agent program no device opens an access of, for a Review 1 (`agent_hub.agents.implementer`);
    None for a Review 2."""


@dataclass(frozen=True)
class Kept:
    """A reviewer that runs its task's own combination (module docstring): nothing is stored for it, and `access` says
    where it may go (`Combination.devices`, `Combination.needs`)."""

    access: Combination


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


def on_first(
    connection: Connection,
    held: Combination,
    *,
    task: UUID,
    owner: UUID,
    org: UUID | None,
    wg: UUID | None,
    model: str,
    now: datetime | None,
    admin_on: bool,
) -> Combination | None:
    """The own combination of a reviewer on a base's `review2_model` (`model`) for a task pinned to `held` of another
    program: the first program with the access kind of the task - an own API key only while the owner holds one, else a
    subscription, whose access decision applies its crossing rule. Never DFX access: a task on a subscription or an own
    key does not turn into a paid one. A subscription names the devices that open a usable one (`opened`)."""
    from agent_hub.models import access  # noqa: PLC0415 - the access module imports this package

    key = subscription_kinds.BY_PROGRAM[combinations.CLAUDE_CODE].api_key_kind
    own_key = held.kind == combinations.API_KEY and access.has_record(connection, owner, key)
    if own_key:
        return combinations.find(combinations.CLAUDE_CODE, combinations.CLAUDE, combinations.API_KEY)
    return opened(connection, task=task, owner=owner, org=org, wg=wg, model=model, now=now, admin_on=admin_on)


def opened(
    connection: Connection,
    *,
    task: UUID,
    owner: UUID,
    org: UUID | None,
    wg: UUID | None,
    model: str,
    now: datetime | None,
    admin_on: bool,
    features: tuple[str, ...] = (),
) -> Combination | None:
    """The first program on a subscription with the devices that open one a reviewer on `model` can use now
    (`_access`), so it goes to one of them as a reviewer of the second program does. While none is usable, or none of
    these devices could ever start a child of the workgroup `wg` (`load.other_structural`, with the `features` it
    needs), it names no device: the base's model is the last one a review has, so the reviewer starts and its access
    decision says what it waits for."""
    from agent_hub.scheduler import load  # noqa: PLC0415 - the scheduler imports this package

    found, _reason = _access(
        connection,
        combinations.CLAUDE_CODE,
        task=task,
        owner=owner,
        org=org,
        model=model,
        now=now,
        admin_on=admin_on,
        only=combinations.SUBSCRIPTION,
    )
    devices = None if found is None else found.devices
    if devices is None or wg is None or load.other_structural(connection, wg, NO_DEVICE, features, devices):
        return found or combinations.find(combinations.CLAUDE_CODE, combinations.CLAUDE, combinations.SUBSCRIPTION)
    return combinations.find(combinations.CLAUDE_CODE, combinations.CLAUDE, combinations.SUBSCRIPTION)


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
    wg: UUID | None = None,
    now: datetime | None = None,
) -> Combination | Kept | Fallback | None:
    """The decision for a `subagent.request` (module docstring); `held` is the task's effective pin, `org` the task's
    organization, whose subscriptions of the family serve besides the owner's own, `wg` its workgroup, whose devices a
    reviewer of the first program is restricted to (`opened`). Whenever the preferred model
    cannot be used for the task, the `Fallback` to the base's `review2_model` with its reason (ADR-1882 amendment of
    2026-12-23, `agent_hub.agents.review2_fallback`): nobody holds a record of the family, the reviewer's subscription
    is used up, or a reviewer of the program for the task failed before it worked within
    `review2_fallback.start_window` (`now`; None reads no failed reviewer), or a free subscription no device can run it
    on. The placement adds `no_device` for the workgroup (`agent_hub.operations.register`). Production logs the task
    read are no reason (module docstring). A task that runs
    the preferred model's program itself is judged for its own access kind: usable, its reviewer is a `Kept`, and only
    its fallback, or a request of a base's `review2_model`, gives the reviewer a combination of its own
    (`on_first`)."""
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    found_preferred = None if model is None else preferred_of(model)
    if profile != PROFILE or model is None or not features.enabled(MULTI_AGENT):
        return None
    admin_on = features.enabled(ADMIN_PRIVATE_ACCESSES)
    if found_preferred is None:
        # a base's `review2_model` itself: a first-program task's pin allows it, no other one's does
        if held is None or not held.further or held.relayed or model not in base_models():
            return None
        return on_first(
            connection, held, task=task_id, owner=owner, org=org, wg=wg, model=model, now=now, admin_on=admin_on
        )
    program, base_model = found_preferred
    other = held is not None and held.program not in (combinations.CLAUDE_CODE, program)
    if other or not policy.in_effect(program) or program not in FAMILY_OF:
        return None
    own = held if held is not None and held.program == program else None  # the task runs the program itself
    only = None if own is None else own.kind
    found, reason = _access(
        connection, program, task=task_id, owner=owner, org=org, model=model, now=now, admin_on=admin_on, only=only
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
            combination=None
            if own is None
            else on_first(
                connection,
                own,
                task=task_id,
                owner=owner,
                org=org,
                wg=wg,
                model=base_model,
                now=now,
                admin_on=admin_on,
            ),
        )
    return found if own is None else Kept(found)


def usable(
    connection: Connection,
    program: str,
    *,
    task: UUID,
    owner: UUID,
    org: UUID,
    model: str | None,
    now: datetime,
    admin_on: bool,
    only: str | None = None,
    wg: UUID | None = None,
    stored: str = combinations.SUBSCRIPTION,
) -> tuple[Combination | None, str | None]:
    """The access of a reviewer of `program` now, as its request decides it (`_access`; `model` None: a subagent whose
    program the hub chose, which a refusal of one model does not touch): the combination with the device
    feature it needs (`Combination.needs`), or None with the reason of the fallback (`quota`, `credential`,
    `no_device`). The next
    attempt of a refused reviewer asks it again (`agent_hub.sessions.child_retry`), because the records may have been
    used up since its request. `only` as in `_access`: the access kind of a reviewer that runs its task's combination
    (`Kept`). A reviewer of the first program on a base's `review2_model` (`on_first`) has the devices of `opened` and
    never a reason: there is no other model to fall back to. One whose stored access kind `stored` is an API key keeps
    it: `(None, None)` without a statement, as for every other program without a family here."""
    if program in FAMILY_OF:
        return _access(
            connection, program, task=task, owner=owner, org=org, model=model, now=now, admin_on=admin_on, only=only
        )
    if program not in subscription_kinds.BY_PROGRAM or model is None or stored != combinations.SUBSCRIPTION:
        return None, None
    found = opened(
        connection,
        task=task,
        owner=owner,
        org=org,
        wg=wg,
        model=model,
        now=now,
        admin_on=admin_on,
        features=(SUBAGENT_RETRY,),
    )
    return found, None


def record_kinds(program: str) -> tuple[str | None, tuple[str, ...]]:
    """The records whose absence is the reason `credential` of `_access` for a reviewer of `program`: the kind the
    organization holds of the family's subscription (`access.org_record`), and the kinds of the owner's own records of
    the family - its subscription and its API key (`access.has_record`; of the subscription's kind also a further
    record of the own sessions). The one source of that reason for the live read of
    `agent_hub.agents.review2_fallback.NO_ACCESS_OF_TASKS`."""
    family = FAMILY_OF[program]
    subscription = combinations.find(program, family, combinations.SUBSCRIPTION)
    api_key = combinations.find(program, family, combinations.API_KEY)
    org = None if subscription is None else subscription.credential_kind
    return org, tuple(item.credential_kind for item in (subscription, api_key) if item is not None)


def _access(
    connection: Connection,
    program: str,
    *,
    task: UUID,
    owner: UUID,
    org: UUID | None,
    model: str | None,
    now: datetime | None,
    admin_on: bool = False,
    only: str | None = None,
) -> tuple[Combination | None, str | None]:
    """The combination the reviewer runs on and, when there is none it could use now, why (`decide`): by the walk of
    every session (`agent_hub.models.access.walk`), asked before the reviewer exists - the owner's own subscription of
    the family, else the organization's where the crossing rules allow it, else the owner's API key of the family, which
    is never used up. An own subscription its provider refused or that needs a login bars nothing
    (`access.own_refusal`), and one whose account an organization of the owner holds is skipped where every device of
    the organization that opens it opens that record as well (`opening.yields_in`). A free one serves on the devices
    that open it and leaves the others to the subscriptions below; one that is only used up leaves the
    organization's to an owner with the setting `fallback_own_to_dfx` or a task with the consent (`access.crosses`), as
    a session of the owner would wait for it otherwise - without them only on the devices where it gives way. Which
    subscription serves, by the rule of KONZEPT E-73, the access decision says when the reviewer starts.
    `credential` when neither the organization nor the owner holds a record of the family that works, `quota` when one
    is there and none can be used now. `no_device` when one is free and no device of the organization can run the
    reviewer on it, also because the only kind of device it verifies on does not run the program. A record the
    session's device cannot open is the access decision's to judge: a reviewer that gets no access before it works
    fails (`model_quota_exhausted`, ADR-1882 amendment of 2026-12-21 point 7), and the parent's next request falls
    back with `start_failed`. For an admin's private organization the records of the organizations it is served for
    count as well (ADR-1907: `shared.admin_orgs` without a device, the reading of the views, one
    `shared.admin_records`, which judges the volume bound again with the records and fails closed); they are read only
    while a device opens nothing the organization itself holds, and only while `admin_on` - the switch
    `admin_private_accesses` of the request's configuration - is on.

    A further record counts while a device of the organization can run a session on it (`shared.takes_further`,
    ADR-1882), which is read once, and only when `org` holds a further record or is served for another organization.
    The records of one organization are judged at once (`review2_fallback.judged`): one that is used up or needs a login
    is passed over for another. So is one the hub's verdict does not verify, by the rule of the walk (`_verified`): its
    writer left the organization or is no admin any more. The walk judges a platform device with the verified platform
    state and every other one without it, so a record counts for the kinds of the organization's devices it verifies on
    (`verdict.where`), and the reviewer goes to one of those. The combination names the device feature (`needs`) when
    the one every runner opens is not usable, and the devices that open one of the usable records (`devices`,
    `_Placed`: by the key of its owner, its feature and, for one of the pool alone, a platform device), so the reviewer
    goes only to a device whose access decision can give it one. The devices are those of every usable subscription
    together, the own login's too: the next holder is asked until every device of the organization that runs the program
    opens one. A record no device takes serves nobody and is passed over.

    Last count the records persons released for these organizations, by name or through the operator's pool, as the walk
    reads them (`shared.lent`), while a device of the organization opens those (`PROGRAM_PERSONAL`) - of the pool alone
    a platform device (`shared.startable`): read only while a device opens nothing an organization holds. One of
    the pool alone that no device can start stays among them without a device, also where the organization has no
    platform device or none that opens it: it serves nobody, and the answer is `no_device`.

    The owner's further records of the own sessions (`access.own_serving`) are own ones like the marked one, whether
    there is one or not, on the devices that take such records (`_own_records`).

    `only`: the one access kind that counts, for a reviewer that runs its task's own combination; None: both.

    A reviewer of the first program is judged by the same rule for its devices (`opened`); no record of that program
    needs a feature of its device (`shared.Release.needs`)."""
    from agent_hub.models import access, limits  # noqa: PLC0415 - the access module imports this package
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach this package

    entry = subscription_kinds.BY_PROGRAM[program]
    subscription = combinations.find(program, entry.family, combinations.SUBSCRIPTION)
    api_key = combinations.find(program, entry.family, combinations.API_KEY)
    assert subscription is not None  # every program with a subscription runs on both kinds
    assert api_key is not None
    kind = entry.kind
    family = None if kind in shared.walk_kinds() else entry.family  # None names the first program's own keys
    subscribed = only in (None, combinations.SUBSCRIPTION)
    placed, own = _Placed(connection, org, family, owner=owner, admin_on=admin_on), _Own()
    if subscribed and access.has_record(connection, owner, kind):
        own = _own_login(connection, placed, task=task, owner=owner, kind=kind, model=model, now=now, admin_on=admin_on)
    if subscribed and now is not None and not placed.everywhere():
        own = own.beside(_own_records(connection, placed, task=task, owner=owner, kind=kind, model=model, now=now))
    quota = own.quota

    @cache
    def takes(feature: str) -> bool:
        return org is not None and shared.takes_further(connection, org, feature)

    holders: Iterable[tuple[UUID, UUID | None, dict[UUID, frozenset[Opening]], str | None]] = ()
    if org is not None and subscribed and not own.barred and not placed.everywhere():
        holders = _holders(connection, org, owner=owner, kind=kind, admin_on=admin_on, takes=takes, kinds=placed.kinds)
    for holder, primary, found, needs in holders:
        free = set(found)
        if found and now is not None:
            free, used_up = review2_fallback.judged(
                connection, list(found), primary, limits.own_key(holder, family), model=model, now=now
            )
            quota = quota or used_up
        if free:
            opened = {item for record in free for item in found[record]}
            placed.add(opened, None if primary in free else needs, within=own.within)
        if placed.everywhere():
            break  # no other holder adds a device
    serves = placed.combination(subscription)
    if serves is None and only in (None, combinations.API_KEY):
        serves = api_key if access.has_record(connection, owner, entry.api_key_kind) else None
    if serves is not None:
        return serves, None
    if quota:
        return None, review2_fallback.QUOTA
    return None, review2_fallback.NO_DEVICE if placed.nowhere else review2_fallback.CREDENTIAL


class _Placed:
    """The devices a reviewer in `org` can go to on its usable accesses, put together over all of them (`_access`): the
    records of one holder may open on other devices than those of the next, and the placement leaves some out - the
    parent's while its runner takes no child beside it -, so no holder's devices stand for all."""

    def __init__(
        self, connection: Connection, org: UUID | None, family: str | None, *, owner: UUID, admin_on: bool
    ) -> None:
        self.connection, self.org, self.family = connection, org, family
        self.owner, self.admin_on = owner, admin_on
        self._serving: dict[bool, list[Machine]] = {}
        self.nowhere = False
        """A usable access has no device that takes it."""
        self._anywhere = False
        self._asks: set[str | None] = set()

    @cached_property
    def machines(self) -> list[Machine]:
        from agent_hub.subscriptions import opening  # noqa: PLC0415 - as in `_access`

        return [] if self.org is None else opening.of_org(self.connection, self.org, self.family)

    def kinds(self) -> set[bool]:
        """The kinds of the organization's devices a record is judged for (`_verified`): a platform device or another
        one. A device that lacks the reviewer's program counts as well: a login that verifies there alone works and has
        no device (`nowhere`), which is another reason than no login (`_access`)."""
        return self._kinds

    @cached_property
    def _kinds(self) -> set[bool]:
        from agent_hub.subscriptions import opening  # noqa: PLC0415 - as in `_access`

        found = {machine.platform for machine in self.machines}
        if self.org is not None and self.family is not None and len(found) < 2:  # every device runs the first program
            found |= {machine.platform for machine in opening.of_org(self.connection, self.org, None)}
        return found or {False}

    def _judging(self, org: UUID, accesses: Collection[Opening]) -> list[Machine]:
        """`machines` with the organizations whose subscriptions serve the reviewer on each: those an admin's private
        organization is served for differ between the devices, and are read once, with the first record `org` itself
        does not have."""
        from agent_hub.subscriptions import opening  # noqa: PLC0415 - as in `_access`

        foreign = opening.foreign(accesses, org)
        if foreign not in self._serving:
            self._serving[foreign] = opening.served(
                self.connection, self.machines, accesses, owner=self.owner, org=org, private=self.admin_on
            )
        return self._serving[foreign]

    @cached_property
    def _every(self) -> frozenset[str]:
        return frozenset(machine.id for machine in self.machines)

    @cached_property
    def _reach(self) -> Reach:
        from agent_hub.subscriptions import opening  # noqa: PLC0415 - as in `_access`

        return opening.Reach()

    def add(
        self,
        accesses: Collection[Opening],
        needs: str | None,
        *,
        within: frozenset[str] | None = None,
        without: frozenset[str] = frozenset(),
    ) -> None:
        """One usable access through `accesses`, whose device needs `needs`. `within`: the only devices it may serve on,
        each of which has to open it; `without`: those it does not serve on. Without an organization no device is
        judged."""
        from agent_hub.subscriptions import opening  # noqa: PLC0415 - as in `_access`

        if self.org is None:
            self._anywhere = True
            return
        found = opening.reach(self.connection, self._judging(self.org, accesses), accesses)
        found = found.on(self._every - without) if within is None else opening.Reach(found.opening & within)
        if not found.devices():
            self.nowhere = True
            return
        self._reach |= found
        self._asks.add(needs)

    def everywhere(self) -> bool:
        """Every device of the organization that runs the program opens one of the accesses."""
        return self._anywhere or (bool(self._reach.opening) and self._reach.opening == self._every)

    def combination(self, subscription: Combination) -> Combination | None:
        """`subscription` with the devices it serves on, None where it serves on none. Each device has what its own
        access needs, so `needs` names a feature only when all of the accesses need the same one."""
        if self._anywhere:
            return subscription
        devices = self._reach.devices()
        if not devices:
            return None
        return replace(subscription, needs=next(iter(self._asks)) if len(self._asks) == 1 else None, devices=devices)


@dataclass(frozen=True)
class _Own:
    """What the own login of the reviewer's owner leaves to the other subscriptions (`_own_login`)."""

    quota: bool = False
    """It works and is used up."""
    barred: bool = False
    """It keeps the organization's away on every device."""
    within: frozenset[str] | None = None
    """The only devices an organization's records may serve on, those where it gives way; None: every one."""

    def beside(self, other: _Own) -> _Own:
        """What both leave together: a device each of them leaves."""
        parts = [item.within for item in (self, other) if item.within is not None]
        within = frozenset.intersection(*parts) if parts else None
        barred = self.barred or other.barred or (within is not None and not within)
        return _Own(self.quota or other.quota, barred, within)


def _own_login(
    connection: Connection,
    placed: _Placed,
    *,
    task: UUID,
    owner: UUID,
    kind: str,
    model: str | None,
    now: datetime | None,
    admin_on: bool,
) -> _Own:
    """The own login of `owner` in the reviewer's request (`_access`): a free one serves on the devices that open it,
    but where it gives way (`opening.yields_in`), and is added to `placed`; one that gives way on
    every device is none."""
    from agent_hub.models import access, limits  # noqa: PLC0415 - as in `_access`
    from agent_hub.subscriptions import opening  # noqa: PLC0415 - the same

    yields, family = opening.Yields(), placed.family
    if placed.org is not None:
        yields = opening.yields_in(
            connection, owner, family, placed.org, lambda: _platform(connection), private=admin_on
        )
    if yields.everywhere:
        return _Own()
    refusal, used_up = None, False
    if now is not None:
        key = limits.own_key(owner, family)
        held = limits.active(connection, [key], now).get(key, [])
        refusal = access.own_refusal(connection, owner, held, kind)
        used_up = refusal is None and review2_fallback.quota_used_up(
            connection, owner=owner, held=held, family=family, model=model, now=now
        )
    if refusal is not None:
        return _Own(quota=refusal != access.TOKEN)
    if not used_up:
        placed.add({opening.Opening(str(owner))}, None, without=yields.devices)
        if placed.everywhere():
            return _Own(barred=True)  # nothing else is asked
    if access.crosses(connection, owner, task):
        return _Own(quota=used_up)
    return _Own(quota=used_up, barred=not yields.devices, within=yields.devices or None)


def _own_records(
    connection: Connection,
    placed: _Placed,
    *,
    task: UUID,
    owner: UUID,
    kind: str,
    model: str | None,
    now: datetime,
) -> _Own:
    """The records `owner` uses for the own sessions besides the marked one (`access.own_serving`, ADR-1882) in the
    reviewer's request (`_access`): a free one serves on the devices that take such records and open it, and each keeps
    the organization's away from those devices unless the owner allows the crossing. It counts only on the kind of
    devices the hub's verdict verifies it for (`verdict.where`), as in the walk; one that verifies nowhere, one its
    provider refused and one that needs a login are no access, so they bar nothing."""
    from agent_hub.models import access, limits  # noqa: PLC0415 - as in `_access`
    from agent_hub.subscriptions import opening, shared, verdict  # noqa: PLC0415 - the same

    def serving(state: PlatformState | None) -> dict[UUID, UUID]:
        found = access.own_serving(connection, owner, kind, platform=state, now=now)
        return {release.id: release.owner for release in found}

    alike: dict[Where, list[UUID]] = {}
    for record, (_owner, where) in verdict.where(serving, _platform(connection), placed.kinds()).items():
        alike.setdefault(where, []).append(record)
    every = frozenset(machine.id for machine in placed.machines) if alike else frozenset()
    takers = shared.takes_own(connection, every) if every else set()
    key, quota, barring = limits.own_key(owner, placed.family), False, set[str]()
    for where, records in alike.items():
        on = {machine.id for machine in placed.machines if machine.id in takers and where.on(machine.platform)}
        if not on:
            continue
        free, used_up = review2_fallback.judged(connection, records, None, key, model=model, now=now)
        if free:
            placed.add({opening.Opening(str(owner))}, OWN_RECORDS, without=every - on)
        quota, barring = quota or used_up, barring | on
    if not barring or access.crosses(connection, owner, task):
        return _Own(quota=quota)
    return _Own(quota=quota, within=every - barring)


def _holders(
    connection: Connection,
    org: UUID,
    *,
    owner: UUID,
    kind: str,
    admin_on: bool,
    takes: Callable[[str], bool],
    kinds: Callable[[], Collection[bool]],
) -> Iterator[tuple[UUID, UUID | None, dict[UUID, frozenset[Opening]], str | None]]:
    """The organizations whose subscriptions of the kind `kind` serve a reviewer in `org`, lazily, each with the record
    every runner opens, its verified ones among that and the further ones (while `takes`), each with what opens it, the
    organizations whose sessions it serves included (`Opening.orgs`), and the feature a device needs for the further
    ones: the task's own, then - for an admin's private organization, while `admin_on` - each it is served for, then
    what persons released for any of these; each read only when the ones before do not serve every device. Every
    device opens the records of the first program, so none of them names a feature.
    `kinds`: the kinds of devices a record is judged for (`_verified`), read with the first record."""
    from agent_hub.models import access  # noqa: PLC0415 - as in `_access`
    from agent_hub.subscriptions import opening, shared  # noqa: PLC0415 - the same

    everywhere = kind in shared.walk_kinds()
    of_org, of_person = (None, None) if everywhere else (PROGRAM_RECORDS, PROGRAM_PERSONAL)

    def of_holder(holder: UUID, primary: UUID | None, records: Mapping[UUID, Where]) -> dict[UUID, frozenset[Opening]]:
        needs = {record: None if record == primary else of_org for record in records}
        orgs = frozenset({str(holder)})
        return {
            record: frozenset({opening.Opening(str(holder), needs[record], where=on, orgs=orgs)})
            for record, on in records.items()
        }

    primary = access.org_record(connection, org, kind)
    further = shared.org_further(connection, org, kind)
    held = {org: _records(primary, further if further and (of_org is None or takes(of_org)) else ())}
    yield org, primary, of_holder(org, primary, _verified(connection, held, kind, kinds)[org]), of_org
    admin = shared.admin_orgs(connection, org, owner, on=admin_on)  # no statement while it is off
    if admin:
        # the records and the volume bound from one statement, failing closed (ADR-1907 section 7a)
        records = shared.admin_records(connection, org, admin, kind)
        others = shared.admin_further(connection, org, admin, kind) if of_org is None or takes(of_org) else {}
        held = {UUID(served): _records(records.get(served), others.get(served, ())) for served in admin}
        verified = _verified(connection, held, kind, kinds)
        for served in admin:
            holder, named = UUID(served), records.get(served)
            yield holder, named, of_holder(holder, named, verified[holder]), of_org
    asked, platform = [str(org), *admin], _platform(connection)
    placeable = of_person is None or takes(of_person)
    if placeable or (platform is not None and any(platform.operator_subscribed(item) for item in asked)):
        # all of them as one: none has marks beside its own ID's, so whose they are makes no difference
        released: dict[UUID, list[UUID]] = {}
        opens: dict[UUID, frozenset[Opening]] = {}
        if everywhere:  # `shared.lent` tells the records of a further program apart alone
            bounded = str(org) if admin else None
            offered = shared.released_in(connection, asked, platform, kinds=(kind,), private=bounded)
            lent = [item for item in offered if str(item.owner) not in asked]
        else:
            lent = shared.lent(connection, asked, platform, kind, private=org)
        # one of the pool alone stays without a device that takes it: the placement gives it none, and the request
        # learns that a device is missing (`no_device`), not that nobody holds a record (`credential`)
        started = {item.id for item in shared.startable(connection, org, lent)} if placeable else set()
        for item in lent:
            if item.id not in started and not item.only_pooled():
                continue
            released.setdefault(item.owner, []).append(item.id)
            opens[item.id] = opening.Opening.of(item)
        pooled = {record for record, ways in opens.items() if all(way.pooled for way in ways)}
        # one of the pool alone is judged as on a platform device also where the organization has none
        verified = _verified(connection, released, kind, (lambda: {*kinds(), True}) if pooled else kinds, pooled)
        usable = {record: on for records in verified.values() for record, on in records.items()}
        found = {record: frozenset(replace(way, where=on) for way in opens[record]) for record, on in usable.items()}
        yield org, None, found, of_person


def _records(primary: UUID | None, further: Iterable[UUID]) -> list[UUID]:
    """The records of one organization: the one every runner opens, if it holds one, then its further ones."""
    return [*(() if primary is None else (primary,)), *further]


def _platform(connection: Connection) -> PlatformState | None:
    """The verified platform state, None before the first binding of the scheduler's settings."""
    from agent_hub.orgs.logs import platform_state  # noqa: PLC0415 - as in `_access`
    from agent_hub.scheduler import settings  # noqa: PLC0415 - the same

    known = settings.access()
    return None if known is None else platform_state(connection, known.root_key)


def _verified(
    connection: Connection,
    held: Mapping[UUID, list[UUID]],
    kind: str,
    kinds: Callable[[], Collection[bool]],
    pooled: Collection[UUID] = (),
) -> dict[UUID, dict[UUID, Where]]:
    """The records of `held` (by owner, of the credential kind `kind`) the hub's verdict verifies on a device of `kinds`
    (`verdict.where`), each owner's in their order and with where: the verdict of the walk (`access._program_reads`), so
    the request counts no record the reviewer's access decision would refuse, and none is passed over that it would
    take. Those of `pooled` come from the operator's pool alone, which only the platform state gives. It is asked once
    per kind for the records of all of them; without a record no statement runs."""
    from agent_hub.subscriptions import verdict  # noqa: PLC0415 - as in `_access`

    owners = [(record, owner) for owner, records in held.items() for record in records]
    if not owners:
        return {owner: {} for owner in held}

    def verified(state: PlatformState | None) -> dict[UUID, UUID]:
        asked = [(record, owner) for record, owner in owners if state is not None or record not in pooled]
        judged = verdict.of_records(connection, asked, state, kinds=(kind,))
        return {record: owner for record, owner in asked if judged[record] == verdict.VERIFIED}

    found = verdict.where(verified, _platform(connection), kinds())
    return {
        owner: {record: found[record][1] for record in records if record in found} for owner, records in held.items()
    }


def pin(connection: Connection, session: UUID, combination: Combination, model: str | None, now: datetime) -> None:
    """Write the child's own combination (`hub.session_combination`), once, in the transaction that creates it. `model`:
    the reviewer's preferred Review 2 model; None for a subagent that names no model and whose program the hub chose
    (`agent_hub.agents.choice.for_child`), which runs its program's default - the two kinds of rows differ only here."""
    connection.execute(
        "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s)",
        (session, combination.program, combination.family, combination.kind, model, now),
    )
