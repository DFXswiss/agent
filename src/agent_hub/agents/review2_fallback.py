"""Review 2 falls back to the base's model whenever its preferred model cannot be used for a task (ADR-1882, amendment
of 2026-12-23; rule E-76, ADR-820).

A base of the approval policy may name a preferred Review 2 model with its program beside its `review2_model`
(`agent_hub.automerge.rules.policy`). While the preferred model is in effect (`policy.in_effect`), a review subagent of
a task asks for it (`agent_hub.agents.review_child`); whenever the preferred model cannot be used for that task, the
hub decides the fallback (`reason`, `REASONS`), keeps it (`record`, `hub.review2_fallback`) and starts the reviewer on
the base's `review2_model` instead (`agent_hub.operations.register`). The reasons, in the order the hub checks them:

- `logs_read`: no longer decided. Until ADR-775 section 3 was amended on 2026-12-23 a task that had read production
  logs fell back for this reason; the first and the second agent program's provider families are treated
  alike, and the second program's family runs
  for such a task like the first program's (`agent_hub.agents.combinations.LOG_PROVIDERS`). The value stays in
  `REASONS`, in the column's closed list (migration `20261223105019_review2_fallback`) and in the device state's
  contract, so the rows that name it are read as before and no older runner meets an unknown value;
- `credential`: neither the task's organization nor the task owner holds a record of the program's family that works -
  of the owner's the marked one and every one of the own sessions a device of the organization takes (ADR-1882) -,
  nor is one released for the organization that works;
- `quota`: every subscription of the family the access walk would take (the owner's own, and the organization's where
  the crossing rules allow them, `agent_hub.agents.review_child._access`) is used up by the access decision's own rule
  (`quota_used_up`, `judged`): a limit the hub keeps of it (`limits.EXHAUSTED`, `limits.BLOCKED`, `limits.DEFERRED`, a
  `limits.REFUSED_MODEL` of the preferred model) or its newest reading (`quotas.subscription_state`) - and the owner
  holds no API key of the family;
- `start_failed`: a reviewer of the program for this task failed before it worked, within `start_window`
  (`START_FAILED_SQL`) - for another reason than a lack of room (`capacity_exhausted`) or a device that gave it no VM
  (`stalled` before `vm_ready`, ADR-2928), which say nothing about the program or the model;
- `no_device`: no device of the workgroup could ever start the reviewer - no active one the scheduler could take
  announces the program's runtime and takes a remote child, and the parent's own one does not start it either
  (`agent_hub.operations.placement.startable`), decided before the registration's checks judge the request -, or no
  device of the organization takes the records that are free, such as one of the operator's pool alone while no platform
  device runs the program (`agent_hub.agents.review_child`); the next attempt of a refused reviewer falls back by the
  same rule (`agent_hub.sessions.child_retry.startable`).

**Devices that cannot take the reviewer now are no reason** (ADR-1882 amendment of 2026-12-26): while the devices that
announce the program's runtime are closed for new sessions (a runner rollout pauses each for minutes), offline or full,
the reviewer keeps the preferred model and waits like every other child, until the sweep places it on one of them, also
where a device without that program had room for the base's model. The wait has no bound of its own: a
first child ends once it waited `agent_hub.sessions.child_retry.OVERDUE`, and an attempt waits as every attempt does.

The next attempt of a reviewer a device refused for lack of capacity is judged again by the same access rule before a
device is sought (`agent_hub.sessions.child_retry.usable`): with no usable access it falls back with `quota`,
`credential` or `no_device`, as a request at that moment would.

**A task of the preferred model's own program** falls back for the same reasons: its reviewer is an ordinary child of
the task on the preferred model while its access is usable, and on a fallback a child of the first program with its own
combination (`Fallback.combination`). `no_device` never holds for it: the program runs where its task does.

A fallback counts: every gate that judges the model of a Review 2 - the merge executor's and auto-merge's facts
(`agent_hub.automerge.hubfacts`), the Ready rule, the hub's pull request rows (`agent_hub.pulls.store`), the
coordinator, the guard of open pull requests and the merge obligations - accepts a Review 2 of the base's
`review2_model` beside the preferred one for a pull request one of whose tasks has a fallback (`for_pulls`,
`FALLBACK_OF_PULLS`) or cannot start the preferred model at all (below, `NO_ACCESS_OF_PULLS`). The preferred model
stays preferred: every new reviewer request is decided again, and the reviewer runs the preferred model whenever none
of the reasons holds.

Nothing is removed (E-66): a fallback is a row, written once with the `subagent.request` it was decided for; the
newest row of a task is its reason. The device state names the fallbacks of its tasks (`review2_fallbacks`,
`of_tasks`).

**A task that cannot start the preferred model at all** (ADR-1882, second amendment of 2026-12-23; the owner's
decision of 2026-12-23, "den Hub auf Fable zurückfallen lassen, wenn das Modell fehlt"): while the preferred model is
in effect and neither the task's organization nor the task owner holds a record of its program's family, nor did a
person release one for the organization that a device of it opens (`_released_to`) - the reason `credential` of
`agent_hub.agents.review_child._access`, read live and kept nowhere (`NO_ACCESS_OF_TASKS`); a further record the task
owner uses for the own sessions counts while a device of the organization takes such records (`_unstartable`) -, the
hub's one Review 2 decision for that task's pull requests is the base's `review2_model` before any reviewer is asked
for: every gate counts it (`models_of_pulls`, `for_pulls`, `models_of_tasks`), the device state names it for the task
(`review2_task_models`, `task_models`), so `github.get_pull_request` names it (`agent_runner.github.review2_decision.
for_task`), and the coordinator's `review_2` job names it (`unstartable_pulls`). The moment the organization or the
owner holds such a record, the preferred model applies again without a change of code.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.combinations import Combination
from agent_hub.crypto.ids import uuid7
from agent_hub.db import kept
from agent_hub.log.platform import PlatformState

Connection = psycopg.Connection[Any]

LOGS, CREDENTIAL, QUOTA = "logs_read", "credential", "quota"
START_FAILED, NO_DEVICE = "start_failed", "no_device"
REASONS = (LOGS, CREDENTIAL, QUOTA, START_FAILED, NO_DEVICE)
"""The reasons of a fallback (module docstring), in the order the hub checks them; the closed list of the column
`hub.review2_fallback.reason`. `LOGS` is only read (rows from before 2026-12-23), never decided again (`DECIDED`)."""
DECIDED = tuple(reason for reason in REASONS if reason != LOGS)
"""The reasons the hub decides (module docstring): every reason but `LOGS`, which ADR-775 section 3 as amended on
2026-12-23 no longer gives."""


def start_window() -> timedelta:
    """How long a reviewer of the program that failed before it worked keeps the task on the base's model
    (`START_FAILED_SQL`): the hub's existing window of sessions that failed before they worked
    (`agent_hub.scheduler.health.START_WINDOW_SECONDS`, 30 minutes), reused, not a second number."""
    from agent_hub.scheduler import health  # noqa: PLC0415 - the scheduler imports the agents package

    return timedelta(seconds=health.START_WINDOW_SECONDS)


FIELD = "review2_fallbacks"
"""The field of `GET /v1/device/state` that names the fallbacks of the device's tasks (`of_tasks`)."""
TASK_MODELS = "review2_task_models"
"""The field of `GET /v1/device/state` that names the device's tasks that cannot start the preferred model at all, with
the model their Review 2 names instead (`task_models`)."""


@dataclass(frozen=True)
class Fallback:
    """The hub's decision that a task's Review 2 runs on the base's `model` instead of `preferred` (module docstring),
    with its `reason` (`REASONS`)."""

    model: str
    preferred: str
    program: str
    reason: str
    combination: Combination | None = None
    """The reviewer's own combination, of the first program, for a task that runs the preferred model's program itself:
    the task's pin does not allow the base's model. None for a first-program task, whose own pin does."""


START_FAILED_SQL = (
    "SELECT EXISTS (SELECT 1 FROM hub.session s LEFT JOIN hub.session_combination sc ON sc.session_id = s.id"
    " LEFT JOIN hub.task_combination c ON c.task_id = s.task_id"
    " WHERE s.task_id = %s AND s.created_at >= %s AND s.state = 'failed' AND s.first_working_at IS NULL"
    " AND s.state_reason IS DISTINCT FROM 'capacity_exhausted'"
    " AND COALESCE(sc.agent_program, c.agent_program) = %s AND s.requested_model = %s"
    " AND (s.state_reason IS DISTINCT FROM 'stalled' OR EXISTS (SELECT 1 FROM hub.session_transition t"
    " WHERE t.session_id = s.id AND t.state = 'vm_ready')))"
)
"""A reviewer of the program for the task failed before it worked, created within `start_window`: the task's sessions
of the window by the index `session_task` (task, creation) that asked for the preferred model, each probing its own and
its task's combination by their primary keys: a reviewer of a first-program task has its own one
(`agent_hub.agents.review_child.pin`), one of a task of the program runs the task's. One a
device had no room for (`capacity_exhausted`, `agent_hub.sessions.child_retry.REASON`) is left out, and so is one whose
start the hub ended because its device gave it no VM (`stalled` without a transition `vm_ready`, read by the primary key
of `hub.session_transition`; `agent_hub.failover.watchdog.PLACE_SECONDS`, ADR-2928): devices never decide the model of a
review (module docstring)."""


def start_failed(connection: Connection, task: UUID, program: str, model: str, now: datetime) -> bool:
    """Whether a reviewer of `program` on `model` for `task` failed before it worked within `start_window`, for
    another reason than a device without room or without a VM for it (`START_FAILED_SQL`)."""
    row = connection.execute(START_FAILED_SQL, (task, now - start_window(), program, model)).fetchone()
    return bool(row is not None and row[0])


def quota_used_up(
    connection: Connection, *, owner: UUID, held: Iterable[Any], family: str | None, model: str | None, now: datetime
) -> bool:
    """Whether the own subscription of `family` (None: of the first program) that `owner` holds is used up for `model`
    by the access decision's rule
    (`agent_hub.models.access.own_step`): by one of the limits `held` the hub keeps of it that hold now (`_limited`), or
    by its newest reading with a used-up window (`quotas.subscription_state`)."""
    from agent_hub.models import quotas  # noqa: PLC0415 - the models package imports the agents package
    from agent_hub.subscriptions.store import family_reading, reading_of  # noqa: PLC0415 - the same

    if _limited(held, model):
        return True
    reading: dict[str, Any] | None
    if family is None:
        reading = reading_of(connection, owner, owner, primary=True)  # kept with its owner, not with the record
    else:
        reading = family_reading(connection, owner, family)
    return reading is not None and quotas.subscription_state(reading["windows"], now) is not None


def _limited(held: Iterable[Any], model: str | None) -> bool:
    """One of the limits `held` of a subscription makes it unusable for a new session on `model` (`quota_used_up`): a
    deferral as well, which holds for new placements (`access.KEPT`)."""
    from agent_hub.models import limits  # noqa: PLC0415 - the models package imports the agents package

    return any(
        limit.kind in limits.STATE_KINDS or (limit.kind == limits.REFUSED_MODEL and limit.model == model)
        for limit in held
    )


def judged(
    connection: Connection,
    records: Sequence[UUID],
    primary: UUID | None,
    primary_key: str,
    *,
    model: str | None,
    now: datetime,
) -> tuple[set[UUID], bool]:
    """The usable ones among the verified records `records` of one organization (ADR-1882,
    `review_child._verified`), and whether another one is used up: each by `quota_used_up`'s rule over its own limits -
    the `primary` one also over those of the family's key `primary_key` - and its own newest reading. One that needs a
    login (`access.NEEDS_LOGIN`) is neither usable nor used up. Three statements for all of them, never one per record
    (ADR-1191)."""
    from agent_hub.models import access, limits, quotas  # noqa: PLC0415 - as in `quota_used_up`
    from agent_hub.subscriptions.store import readings_of  # noqa: PLC0415 - the same

    active = limits.active(connection, [*(str(record) for record in records), primary_key], now)
    needing = access.needing_login(connection, records)
    readings = readings_of(connection, records)
    usable: set[UUID] = set()
    used_up = False
    for record in records:
        if str(record) in needing:
            continue
        held = [*active.get(str(record), []), *(active.get(primary_key, []) if record == primary else [])]
        reading = readings.get(record)
        spent = reading is not None and quotas.subscription_state(reading["windows"], now) is not None
        if spent or _limited(held, model):
            used_up = True
        else:
            usable.add(record)
    return usable, used_up


def record(
    connection: Connection, task: UUID, fallback: Fallback, now: datetime, operation: UUID | None = None
) -> None:
    """Keep the fallback of `task` (module docstring), once per decision; `operation` the `subagent.request` it was
    decided for."""
    connection.execute(
        "INSERT INTO hub.review2_fallback (id, task_id, program, preferred, model, reason, operation_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), task, fallback.program, fallback.preferred, fallback.model, fallback.reason, operation, now),
    )


OF_TASKS = (
    "SELECT k.task_id::text, f.reason, f.model, f.preferred, f.created_at FROM unnest(%s::uuid[]) AS k(task_id)"
    " JOIN LATERAL (SELECT r.reason, r.model, r.preferred, r.created_at FROM hub.review2_fallback r"
    " WHERE r.task_id = k.task_id ORDER BY r.created_at DESC, r.id DESC LIMIT 1) f ON true"
)
"""The newest fallback of each of a set of tasks, one statement: per task one probe of the index
`review2_fallback_task` (task, newest first) that stops at its first row, whatever the length of the task's history
(ADR-1191)."""


def of_tasks(connection: Connection, tasks: Iterable[UUID | str]) -> dict[str, dict[str, str]]:
    """`review2_fallbacks` of the device state (module docstring): per task of `tasks` that has a fallback, its
    newest reason, the model Review 2 ran on instead and the preferred model; none for a task without one."""
    wanted = sorted({str(task) for task in tasks})
    if not wanted:
        return {}
    rows = kept.rows(connection, kept.Read(OF_TASKS, (wanted,)))
    return {
        str(row[0]): {"reason": str(row[1]), "model": str(row[2]), "preferred": str(row[3]), "at": row[4].isoformat()}
        for row in rows
    }


FALLBACK_OF_PULLS = (
    "SELECT DISTINCT ON (ct.repo_id, ct.number) ct.repo_id, ct.number, f.model FROM hub.core_pull_task ct"
    " JOIN unnest(%s::uuid[], %s::int[]) AS k(repo_id, number) ON ct.repo_id = k.repo_id AND ct.number = k.number"
    " JOIN LATERAL (SELECT r.model, r.created_at FROM hub.review2_fallback r WHERE r.task_id = ct.task_id"
    " ORDER BY r.created_at DESC, r.id DESC LIMIT 1) f ON true"
    " ORDER BY ct.repo_id, ct.number, f.created_at DESC"
)
"""The pull requests of a set one of whose tasks has a fallback, with the model of the newest one: the links of each
over the index `core_pull_task_pull` and the newest row of each linked task by `review2_fallback_task` (ADR-1191)."""


def models_of_pulls(connection: Connection, pulls: Iterable[tuple[UUID, int]]) -> dict[tuple[UUID, int], str]:
    """Per pull request of `pulls` (`(repo_id, number)`) one of whose tasks - any task linked to it, whichever reports
    or writes for it - has a fallback or cannot start the preferred model at all (module docstring), the model a
    Review 2 of it may name beside the preferred one: the model of the newest such fallback, else the base's
    `review2_model` of the preferred model none of the tasks' accesses can start (`unstartable_pulls`)."""
    wanted = sorted({(UUID(str(repo)), int(number)) for repo, number in pulls})
    if not wanted:
        return {}
    # sent before the live read and taken after it: in a pipeline both cost one wait (ADR-1191)
    sent = connection.execute(FALLBACK_OF_PULLS, ([repo for repo, _ in wanted], [number for _, number in wanted]))
    found = unstartable_pulls(connection, wanted)
    found.update({(UUID(str(row[0])), int(row[1])): str(row[2]) for row in sent.fetchall()})
    return found


SERVES_OWNER = (
    "EXISTS (SELECT 1 FROM hub.subscription_use su WHERE su.credential_id = {c}.id AND su.orgs ? {c}.owner_id::text)"
)
"""`agent_hub.subscriptions.shared.SERVES_OWNER`, whose imports reach this package (a test keeps both equal): the use of
a record names its owner: an organization's that organization, a person's the own sessions."""
NO_ACCESS = (
    " NOT EXISTS (SELECT 1 FROM hub.credential c WHERE c.owner_id = t.org_id AND c.kind = %(org_kind)s"
    " AND c.owner_kind = 'org' AND c.is_primary AND " + SERVES_OWNER.format(c="c") + ")"
    " AND NOT EXISTS (SELECT 1 FROM hub.credential c WHERE c.owner_id = t.owner_id"
    " AND c.kind = ANY(%(owner_kinds)s::text[]) AND c.is_primary)"
)
"""A task `t` whose organization holds no primary record of the family's subscription that serves it and whose owner
holds no marked own record of the family (`agent_hub.agents.review_child.record_kinds`): the reason `credential` of
`review_child._access`, read live, unless a further record of the organization, one a person released for it or a
further one of the owner's own sessions serves (`HOLDS_FURTHER`, `HOLDS_OWN`, `_unstartable`).
Each is a probe of the unique index `credential_owner_primary`."""
HOLDS_FURTHER = (
    "EXISTS (SELECT 1 FROM hub.credential h WHERE h.owner_id = t.org_id AND h.kind = {kind}"
    " AND h.owner_kind = 'org' AND NOT h.is_primary AND " + SERVES_OWNER.format(c="h") + ")"
)
"""The organization of the task `t` holds a further record of the kind `{kind}` (ADR-1882): one probe of the index
`credential_owner_kinds` that stops at its first further row. Whether it serves is `_unstartable`'s to say."""
HOLDS_OWN = (
    "EXISTS (SELECT 1 FROM hub.credential h WHERE h.owner_id = t.owner_id AND h.kind = {kind}"
    " AND h.owner_kind = 'user' AND NOT h.is_primary AND " + SERVES_OWNER.format(c="h") + ")"
)
"""The owner of the task `t` uses a further record of the kind `{kind}` for the own sessions (ADR-1882,
`shared.own_used`): the owner's records of the kind by the index `credential_owner_kinds`, each with one probe of the
primary key of its use, until the first one. Whether it serves is `_unstartable`'s to say."""
NO_ACCESS_OF_TASKS = (
    "SELECT t.id::text, t.org_id::text, "
    + HOLDS_FURTHER.format(kind="%(org_kind)s")
    + ", "
    + HOLDS_OWN.format(kind="%(org_kind)s")
    + " FROM hub.task t WHERE t.id = ANY(%(tasks)s::uuid[]) AND"
    + NO_ACCESS
)
"""The tasks of a set without a primary or a marked own record (`NO_ACCESS`), each with its organization, whether that
one holds a further record and whether the owner uses one for the own sessions: each task by its primary key, then at
most the probes of `NO_ACCESS`, `HOLDS_FURTHER` and `HOLDS_OWN`."""
NO_ACCESS_OF_PULLS = (
    "SELECT DISTINCT ct.repo_id, ct.number, t.org_id::text, "
    + HOLDS_FURTHER.format(kind="%(org_kind)s")
    + ", "
    + HOLDS_OWN.format(kind="%(org_kind)s")
    + " FROM hub.core_pull_task ct"
    " JOIN unnest(%(repos)s::uuid[], %(numbers)s::int[]) AS k(repo_id, number)"
    " ON ct.repo_id = k.repo_id AND ct.number = k.number"
    " JOIN hub.task t ON t.id = ct.task_id WHERE" + NO_ACCESS
)
"""The pull requests of a set one of whose tasks is without a primary or a marked own record (`NO_ACCESS`), with that
task's organization and what `NO_ACCESS_OF_TASKS` says of both owners: the links of each over the index
`core_pull_task_pull`, each linked task by its primary key, then the same probes per task."""


def _unstartable(
    connection: Connection, rows: Iterable[tuple[Any, str, bool, bool]], program: str, *, jit_off: bool = False
) -> list[Any]:
    """The items among `rows` that cannot start the preferred model of `program` - `(item, organization, whether that
    one holds a further record, whether the task's owner uses one for the own sessions)`, each without a primary and a
    marked own record (`NO_ACCESS`): a further record of the own sessions serves only while a device of the
    organization takes such records (`shared.taking_own`), one of the organization only while the runner of a device of
    it takes such records (`shared.taking_further`), and so does one a person released for the organization
    (`_released_to`). Only the features and the kind of the devices are judged, so an item left out here may still get
    no reviewer: whether a device holds the key of the record's owner, whether the record is used up or needs a login,
    and whether the hub's verdict verifies one the organization or the owner holds are decided by the request
    (`review_child._access`), which then falls back with its own reason. One statement for the organizations that hold
    a further record, one for those of an owner with a further own one, and one for the others (`_released_to`); none
    without a row. `jit_off` as in `shared.released_in`."""
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach this package

    found = list(rows)
    taking = shared.taking_own(connection, {org for _item, org, _further, own in found if own})
    left = [(item, org, further) for item, org, further, own in found if not (own and org in taking)]
    served = shared.taking_further(connection, {org for _item, org, further in left if further})
    served |= _released_to(connection, {org for _item, org, _further in left} - served, program, jit_off=jit_off)
    return [item for item, org, _further in left if org not in served]


def _released_to(connection: Connection, orgs: set[str], program: str, *, jit_off: bool) -> set[str]:
    """Those of `orgs` a reviewer of `program` can start in on a subscription a person released for them, by name or
    through the operator's pool, as `review_child._access` counts it: a device of the organization opens it, of the pool
    alone a platform device (`shared.Release.only_pooled`), and the hub's verdict verifies it for that kind of device
    (`verdict.where`). One statement while no device of `orgs` opens such a record, none without an organization.
    `jit_off` as in `shared.released_in`."""
    from agent_hub.agents import review_child  # noqa: PLC0415 - the review child imports this module
    from agent_hub.device.features import PROGRAM_PERSONAL  # noqa: PLC0415 - as `shared` in `_unstartable`
    from agent_hub.subscriptions import shared, verdict  # noqa: PLC0415 - the same

    opening = shared.taking_further(connection, orgs, PROGRAM_PERSONAL)
    kind, _own = review_child.record_kinds(program)
    if not opening or kind is None:
        return set()
    platform = review_child._platform(connection)
    lent = shared.lent(connection, sorted(opening), platform, kind, jit_off=jit_off)
    if not lent:
        return set()

    def verified(state: PlatformState | None) -> dict[UUID, shared.Release]:
        asked = [item for item in lent if item.named or state is not None]
        judged = verdict.of_records(connection, [(item.id, item.owner) for item in asked], state, kinds=(kind,))
        return {item.id: item for item in asked if judged[item.id] == verdict.VERIFIED}

    found = verdict.where(verified, platform, (True, False)).values()
    there = {org for item, on in found if on.there for org in (*item.named, *item.pooled)}
    elsewhere = {org for item, on in found if on.elsewhere for org in item.named}
    both = there & elsewhere  # whatever kind the device of the organization is that opens released records
    return (
        both
        | shared.taking_further(connection, there - both, PROGRAM_PERSONAL, platform=True)
        | shared.taking_further(connection, elsewhere - both, PROGRAM_PERSONAL, elsewhere=True)
    )


def _in_effect() -> list[tuple[str, str, str]]:
    """`(preferred, program, model)` of every preferred Review 2 model of the shipped policy that is in effect now
    (`agent_hub.automerge.rules.policy.in_effect`) and has a family the reviewer's access walk knows
    (`review_child.FAMILY_OF`), with the base's `review2_model`; a fact of the release, no statement."""
    from agent_hub.agents import review_child  # noqa: PLC0415 - the review child imports this module
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    return [
        (preferred, program, model)
        for preferred, (program, model) in sorted(review_child.preferred_models().items())
        if program in review_child.FAMILY_OF and policy.in_effect(program)
    ]


def _kinds(program: str) -> dict[str, Any]:
    from agent_hub.agents import review_child  # noqa: PLC0415 - the review child imports this module

    org_kind, owner_kinds = review_child.record_kinds(program)
    return {"org_kind": org_kind, "owner_kinds": list(owner_kinds)}


def task_models(connection: Connection, tasks: Iterable[UUID | str]) -> dict[str, dict[str, str]]:
    """`review2_task_models` of the device state (module docstring, "A task that cannot start the preferred model at
    all"): per task of `tasks` none of whose accesses can start a preferred model in effect, that preferred model with
    the base's `review2_model` Review 2 names instead (`{preferred: model}`); none for every other task. One statement
    per preferred model in effect (`_unstartable` adds its own only where a task is without a primary and an own
    record), none while no preferred model is in effect."""
    wanted = sorted({str(task) for task in tasks})
    found: dict[str, dict[str, str]] = {}
    if not wanted:
        return found
    for preferred, program, model in _in_effect():
        rows = connection.execute(NO_ACCESS_OF_TASKS, {"tasks": wanted, **_kinds(program)}).fetchall()
        for task in _unstartable(connection, rows, program):
            found.setdefault(str(task), {})[preferred] = model
    return found


OF_TASKS_LIVE = (
    "SELECT t.id::text, f.reason, f.model, f.preferred, f.created_at, t.org_id::text{flags} FROM hub.task t"
    " LEFT JOIN LATERAL (SELECT r.reason, r.model, r.preferred, r.created_at FROM hub.review2_fallback r"
    " WHERE r.task_id = t.id ORDER BY r.created_at DESC, r.id DESC LIMIT 1) f ON true{joins}"
    " WHERE t.id = ANY(%(tasks)s::uuid[])"
)
"""`OF_TASKS` and `NO_ACCESS_OF_TASKS` of a set of tasks in one statement (`of_tasks_and_models`): per task its primary
key (the tasks of the set by the index of `hub.task`, never a scan of the table), one probe of the index
`review2_fallback_task` that stops at its first row, and per preferred model in effect the records of `NO_ACCESS` as
two outer joins `{joins}` (`_access_joins`: the organization's primary record of the kind and the owner's first record
of the family, each a lateral join of at most one row) and one column `{flags}`: null when one was found, else whether
the organization holds a further record and whether the owner uses one for the own sessions (`HOLDS_FURTHER`,
`HOLDS_OWN`, read only then)."""


def _access_joins(index: int) -> tuple[str, str]:
    """The column and the outer joins of `NO_ACCESS` for the `index`-th preferred model in effect, with its own
    parameters (`OF_TASKS_LIVE`)."""
    org, own = f"co{index}", f"cu{index}"
    kind = f"%(org_kind_{index})s"
    further = f"ARRAY[{HOLDS_FURTHER.format(kind=kind)}, {HOLDS_OWN.format(kind=kind)}]"
    joins = (
        f" LEFT JOIN LATERAL (SELECT 1 AS found FROM hub.credential c WHERE c.owner_id = t.org_id"
        f" AND c.kind = %(org_kind_{index})s AND c.owner_kind = 'org' AND c.is_primary"
        f" AND {SERVES_OWNER.format(c='c')} LIMIT 1) {org} ON true"
        f" LEFT JOIN LATERAL (SELECT 1 AS found FROM hub.credential c WHERE c.owner_id = t.owner_id"
        f" AND c.kind = ANY(%(owner_kinds_{index})s::text[]) AND c.is_primary LIMIT 1) {own} ON true"
    )
    return f", CASE WHEN {org}.found IS NULL AND {own}.found IS NULL THEN {further} END", joins


def of_tasks_and_models_read(
    tasks: Iterable[UUID | str], effect: Sequence[tuple[str, str, str]] | None = None
) -> kept.Read:
    """The first read of `of_tasks_and_models` for at least one task, with the flags of each model of `effect`
    (`_in_effect`, read here when it is not given). Who reads the flags gives its own list: a model may come into effect
    between two reads of it."""
    wanted = sorted({str(task) for task in tasks})
    if effect is None:
        effect = _in_effect()
    if not effect:
        return kept.Read(OF_TASKS, (wanted,))
    params: dict[str, Any] = {"tasks": wanted}
    for index, (_preferred, program, _model) in enumerate(effect):
        kinds = _kinds(program)
        params[f"org_kind_{index}"], params[f"owner_kinds_{index}"] = kinds["org_kind"], kinds["owner_kinds"]
    parts = [_access_joins(index) for index in range(len(effect))]
    statement = OF_TASKS_LIVE.format(flags="".join(flag for flag, _ in parts), joins="".join(join for _, join in parts))
    return kept.Read(statement, params)


def of_tasks_and_models(
    connection: Connection, tasks: Iterable[UUID | str]
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    """`of_tasks` and `task_models` of `tasks` in one statement (`OF_TASKS_LIVE`), for the device state, whose request
    so reads the fallbacks and the live read of its tasks with the statement it ran for the fallbacks alone (ADR-1191;
    `_unstartable` adds its own only where a task is without a primary and an own record); while no preferred model is
    in effect, `of_tasks` alone. The state's transaction runs without JIT compilation already
    (`agent_hub.device.routes.STATE_SNAPSHOT`), so no read here sets it again in a savepoint of its own."""
    wanted = sorted({str(task) for task in tasks})
    if not wanted:
        return {}, {}
    effect = _in_effect()
    if not effect:
        return of_tasks(connection, wanted), {}
    fallbacks: dict[str, dict[str, str]] = {}
    models: dict[str, dict[str, str]] = {}
    without: list[list[tuple[str, str, bool, bool]]] = [[] for _ in effect]
    for row in kept.rows(connection, of_tasks_and_models_read(wanted, effect)):
        task = str(row[0])
        if row[1] is not None:
            fallbacks[task] = {
                "reason": str(row[1]), "model": str(row[2]), "preferred": str(row[3]), "at": row[4].isoformat()
            }  # fmt: skip
        for index, held in enumerate(row[6:]):
            if held is not None:
                without[index].append((task, str(row[5]), bool(held[0]), bool(held[1])))
    for (preferred, program, model), found in zip(effect, without, strict=True):
        for task in _unstartable(connection, found, program, jit_off=True):
            models.setdefault(task, {})[preferred] = model
    return fallbacks, models


def unstartable_pulls(connection: Connection, pulls: Iterable[tuple[UUID, int]]) -> dict[tuple[UUID, int], str]:
    """Per pull request of `pulls` (`(repo_id, number)`) one of whose linked tasks cannot start a preferred model in
    effect (`NO_ACCESS_OF_PULLS`), the base's `review2_model` Review 2 of it names instead - the hub's one decision for
    that pull request (module docstring). One statement per preferred model in effect; `_unstartable` adds its own only
    where a linked task is without a primary and an own record."""
    wanted = sorted({(UUID(str(repo)), int(number)) for repo, number in pulls})
    found: dict[tuple[UUID, int], str] = {}
    if not wanted:
        return found
    repos, numbers = [repo for repo, _ in wanted], [number for _, number in wanted]
    for _preferred, program, model in _in_effect():
        rows = connection.execute(NO_ACCESS_OF_PULLS, {"repos": repos, "numbers": numbers, **_kinds(program)})
        without = [
            ((UUID(str(repo)), int(number)), str(org), bool(further), bool(own))
            for repo, number, org, further, own in rows.fetchall()
        ]
        for key in _unstartable(connection, without, program):
            found.setdefault(key, model)
    return found


def models_of_tasks(connection: Connection, tasks: Iterable[UUID | str]) -> dict[str, str]:
    """Per task of `tasks` that has a fallback (`of_tasks`, its newest model) or cannot start a preferred model in
    effect (`task_models`), the model a Review 2 for it may name beside the preferred one."""
    wanted = sorted({str(task) for task in tasks})
    if not wanted:
        return {}
    found = {task: next(iter(models.values())) for task, models in task_models(connection, wanted).items()}
    found.update({task: entry["model"] for task, entry in of_tasks(connection, wanted).items()})
    return found


def for_pulls(connection: Connection, pulls: Iterable[tuple[UUID, int]]) -> frozenset[tuple[UUID, int]]:
    """The pull requests of `pulls` (`(repo_id, number)`) one of whose tasks has a fallback or cannot start the
    preferred model at all (`models_of_pulls`): a Review 2 of the base's `review2_model` counts for them beside the
    preferred model."""
    return frozenset(models_of_pulls(connection, pulls))


def for_pull(connection: Connection, repo_id: UUID, number: int) -> bool:
    """Whether one of the tasks of the pull request has a fallback (`for_pulls` of one)."""
    return (repo_id, number) in for_pulls(connection, [(repo_id, number)])
