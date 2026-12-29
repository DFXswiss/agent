"""Which stored model credentials give a failed main session its access: the one rule for both agent programs.

A main session that found no model access fails with `model_access_unavailable`, or - when its task is pinned to a
combination (ADR-1027) - with `combination_unavailable` and the detail `credential` of its access decision
(`hub.session_access.cause`). What the platform does next asks this module for the kinds of `hub.credential` that would
serve the session (`serving`), so a login never starts a hopeless attempt of a task of the other program:

- `agent_hub.sessions.model_retry`: the attempts after the owner stored a credential, in the write, on the scheduler's
  worker and by the job, and the one after a failure whose credential arrived meanwhile (ADR-079 section 4, ADR-2431);
- `agent_hub.sessions.recovery` (ADR-371) and `agent_hub.contexts.watch`: whether the owner holds such a credential, so
  the failure is one of the platform.

Of these kinds a subscription counts only while it serves its owner's own sessions (`SERVES`). A subscription its owner
logged out of counts nowhere here, whoever it serves, until a login is stored in it (`records.LOGGED_IN`): the logout is
a new version of the record as a login is, so without this a session that fails after it would take it for a login.

The rule: a pinned task takes exactly the kind of its pin, as `agent_hub.agents.pinning.effective` holds it now; a task
without an effective pin takes the first program's own kinds its owner's preference walks (`agent_hub.models.access
.plan`). A pinned task whose program the hub chose itself, that never worked and for which no person chose a model since
(`CHOSEN_AGAIN`) takes the own kinds of both programs its owner's preference walks (`of_both`): its next attempt chooses
the program again (`agent_hub.sessions.rechoice`, ADR-1027 section 5), so a login of either program continues it. Its
own API keys count only while that choice may take one: not on a subscription its owner logged out of (`ENDED`).
`combination_unavailable` with any other detail (`device_runtime`, `relay`, `feature_off`, ...) is not
answered by a credential, and neither is a pin without a record a runner opens (DFX access, a relayed family).

Beside the own access the walk of a task (`agent_hub.models.access`) takes the subscriptions the one release rule gives
the task's organization (`agent_hub.subscriptions.shared.released_in`, ADR-788; for an admin's private organization also
those of the organizations it is served for, ADR-1907). So a further subscription of the owner counts for a task exactly
where that rule releases it (`released`): one released to nobody, or only to another organization, starts no attempt,
and the task waits for a login. The same holds for both programs; one that only some devices open
(`agent_hub.subscriptions.shared.Release.needs`) counts while a device of the task's organization does. The record must
verify by the hub's verdict (`agent_hub.subscriptions.verdict`) for a kind of device the organization has and the task
may run on (`_restricted`): a platform device judges with the verified platform state and takes the operator's pool as
well, every other device judges without it and takes the releases by name alone.

The hosted orchestrator (ADR-320) runs on the subscriptions of the organization of its owner that serves it
(`agent_hub.models.access.pool_org`), whoever stored them and whatever access its owner prefers, and never on the
owner's own access then: exactly those count for it (`pooled`), on every device its task may run on, not only on the one
where it failed. On a device where no organization serves it, it walks as every session, so there its owner's own access
counts as well, of a program that device runs. One whose program the hub chose and that never worked counts those of
both programs, also without a pin (`CHOSEN_AGAIN`): a hosted orchestrator the hub gave the first program has none as a
rule."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, pinning
from agent_hub.credentials import records
from agent_hub.credentials.eligibility import owners_by_device
from agent_hub.device.features import AGENT_CODEX, PROGRAM_SESSIONS
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, OFF
from agent_hub.models import access
from agent_hub.orgs.logs import platform_state
from agent_hub.profiles.model import ORCHESTRATOR
from agent_hub.scheduler import load, reach, settings
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.subscription_kinds import API_KEY_KINDS, SUBSCRIPTION_KINDS, SUBSCRIPTIONS
from agent_hub.subscriptions import shared, verdict

Connection = psycopg.Connection[Any]
REASONS = (access.UNAVAILABLE, combinations.UNAVAILABLE)
"""The failure reasons of a session that found no model access (a pinned task's is the second)."""
FIRST_KINDS = tuple(access.CREDENTIAL.values())
"""The kinds of the first agent program."""
MODEL_KINDS = FIRST_KINDS + tuple(
    item.credential_kind for item in combinations.ALLOWED if item.further and not item.relayed
)
"""Every credential kind that gives a session model access (05-runner.md section 10.1), of both agent programs."""
NO_KINDS: frozenset[str] = frozenset()
SERVES = f"({shared.OWN_RECORD.format(owner='c.owner_id')} OR NOT {shared.SERVING_KIND}) AND {records.LOGGED_IN}"
"""SQL over a credential `c` of a person: it gives the person's own sessions access - a subscription while it is the
person's own one (`shared.OWN_RECORD`) and its owner did not log out of it (`records.LOGGED_IN`), an API key always."""
CHOSEN_AGAIN = (
    f"CASE WHEN c.task_id IS NULL THEN COALESCE(h.agent_profile->>'name', '') = '{ORCHESTRATOR}'"
    f" ELSE c.by_hub AND c.access_kind <> '{combinations.PLATFORM}' END AND (h.model_id IS NULL OR h.model_by_role)"
    " AND NOT EXISTS (SELECT 1 FROM hub.session w WHERE w.task_id = h.id AND w.first_working_at IS NOT NULL)"
)
"""SQL over a task `h` and its combination `c`, left joined (`CHOICE_JOIN`): the hub chose the program, no person chose
a model since and no session of the task ever worked. A hosted orchestrator the hub gave the first program has as a rule
no combination (`agent_hub.agents.pinning`); any other task without one predates the choice and is never chosen again.
While such a task has no access its next attempt chooses the program again (`agent_hub.sessions.rechoice`), so a login
of either program serves it."""
CHOICE_JOIN = " FROM hub.task h LEFT JOIN hub.task_combination c ON c.task_id = h.id"
"""The task `h` and its combination `c` of `CHOSEN_AGAIN`."""


def _runs_here(kind: str, program: str) -> str:
    """SQL over a credential `c` and a task `h`: `c` is a subscription of `kind`, whose `program` a device of the task's
    workgroup runs; the first program runs on every one. A scalar subquery with `LIMIT 1`, never `EXISTS`
    (`agent_hub.contexts.watch._START_FACTS`)."""
    feature = combinations.RUNTIME_FEATURES.get(program)
    if feature is None:
        return f"c.kind = '{kind}'"
    return (
        f"c.kind = '{kind}' AND (SELECT true{load.ASSIGNED} WHERE a.wg_id = h.wg_id AND a.unassigned_seq IS NULL"
        f" AND '{feature}' = ANY(d.features) LIMIT 1) IS NOT NULL"
    )


ENDED = (
    f"(SELECT bool_or({' OR '.join(_runs_here(entry.kind, entry.program) for entry in SUBSCRIPTIONS)})"
    f" FROM hub.task h JOIN hub.credential c ON {shared.OWN_RECORD.format(owner='h.owner_id')}"
    f" AND NOT ({records.LOGGED_IN}) WHERE h.id = t.id)"
)
"""SQL over a task `t`: its owner logged out of an own subscription, of either program, that keeps the choice of the
program on a subscription beside an own API key (`agent_hub.agents.choice`); null without one."""

FACTS = (
    "pg_catalog.jsonb_build_object('reason', s.state_reason,"
    " 'detail', (SELECT a.cause->>'detail' FROM hub.session_access a WHERE a.session_id = s.id),"
    " 'pinned', (SELECT ARRAY[c.agent_program, c.provider_family, c.access_kind] FROM hub.task_combination c"
    " WHERE c.task_id = t.id),"
    " 'preference', (SELECT u.model_access FROM hub.user_settings u WHERE u.user_id = t.owner_id),"
    f" 'hosted', (SELECT h.agent_profile->>'name' = '{ORCHESTRATOR}' FROM hub.task h WHERE h.id = t.id),"
    f" 'open', (SELECT {CHOSEN_AGAIN}{CHOICE_JOIN} WHERE h.id = t.id),"
    f" 'ended', {ENDED})"
)
"""SQL over a session `s` (`id`, `state_reason`) of a task `t` (`id`, `owner_id`): what `serving` decides on, whether
the task has the profile of a hosted orchestrator (`pooled`), whether the hub chooses its program again
(`CHOSEN_AGAIN`) and whether a logged-out own subscription keeps that choice from an API key (`ENDED`), one column, each
fact one read by a primary key, that of a session that worked one of the task's sessions and the last one of the
owner's records. A read selects it instead of filtering by it, so it stops at its limit."""
OF_SESSION = "SELECT " + FACTS + " FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s"


def _pin(facts: Mapping[str, Any]) -> pinning.Effective | None:
    """The pin of the session of `facts` as it holds now, None when no login helps the session."""
    reason = facts["reason"]
    if reason not in REASONS or (reason == combinations.UNAVAILABLE and facts["detail"] != combinations.CREDENTIAL):
        return None
    known = settings.access()
    pinned = None if facts["pinned"] is None else combinations.find(*facts["pinned"])
    held = pinning.effective(pinned, OFF if known is None else known.features)
    return held if held.unavailable is None else None


def _first_kind(kind: str) -> str | None:
    """The credential kind of the first program for the access `kind`, None for one without a record (DFX access)."""
    return access.CREDENTIAL.get(kind)


def of_both(preference: str | None) -> frozenset[str]:
    """The own kinds of both programs an owner's access preference walks (`access.plan`, None: the default `auto`): what
    serves a task whose program the hub chooses again (`CHOSEN_AGAIN`); none while the owner prefers DFX access."""
    steps = access.plan(preference or "auto")
    return frozenset(
        item.credential_kind if item.further else own
        for item in combinations.ALLOWED
        if item.program in combinations.FULL_PROGRAMS and item.kind in steps and (own := _first_kind(item.kind))
    )


def _open(facts: Mapping[str, Any]) -> bool:
    """The hub chooses the program of the task of `facts` again (`CHOSEN_AGAIN`): only while more than one runs."""
    known = settings.access()
    return bool(facts.get("open")) and known is not None and known.features.enabled(MULTI_AGENT)


def _waits(facts: Mapping[str, Any], pinned: combinations.Combination | None) -> bool:
    """The task of `facts`, which has `pinned` and whose program the hub chooses again, takes no own API key while its
    owner logged out of an own subscription (`ENDED`): the choice stays on a subscription then. Not with a pin to an
    API key, nor for an owner who prefers those."""
    kept = pinned is None or pinned.kind == combinations.SUBSCRIPTION
    return kept and bool(facts.get("ended")) and facts["preference"] != combinations.API_KEY


def serving(facts: Mapping[str, Any]) -> frozenset[str]:
    """The credential kinds that give the session of `facts` (`FACTS`) its access, none when no login helps it."""
    held = _pin(facts)
    if held is None:
        return NO_KINDS
    if _open(facts) and (either := of_both(facts["preference"])):
        return either - API_KEY_KINDS if _waits(facts, held.combination) else either
    if held.combination is None:
        steps = access.plan(facts["preference"] or "auto")
        return frozenset(own for step in steps if (own := _first_kind(step)))
    if held.combination.further:
        return frozenset({held.combination.credential_kind}) & frozenset(MODEL_KINDS)
    kind = _first_kind(held.combination.kind)
    return NO_KINDS if kind is None else frozenset({kind})


def accepted(facts: Mapping[str, Any]) -> frozenset[str]:
    """The kinds whose login may continue the session of `facts`: `serving`, and for a hosted orchestrator the
    subscription of its program as well, that of either one while the hub chooses its program again, whatever its owner
    prefers (`pooled` decides then which record counts)."""
    held = _pin(facts) if facts.get("hosted") else None
    if held is None:
        return serving(facts)
    if _open(facts):
        return serving(facts) | SUBSCRIPTION_KINDS
    pinned = held.combination
    if pinned is None or not pinned.further:
        return serving(facts) | SUBSCRIPTION_KINDS.intersection(FIRST_KINDS)
    return serving(facts) | {replace(pinned, kind=combinations.SUBSCRIPTION).credential_kind}


def facts_of(connection: Connection, session_id: UUID, reason: str | None) -> Mapping[str, Any]:
    """`FACTS` of a session that fails with `reason`, which its row need not name yet; a reason no credential answers
    reads nothing."""
    if reason not in REASONS:
        return {"reason": reason}
    row = connection.execute(OF_SESSION, (session_id,)).fetchone()
    assert row is not None  # the caller holds the session's row
    return {**row[0], "reason": reason}


_STORED = f"SELECT c.id::text, c.updated_at FROM hub.credential c WHERE c.id = ANY(%s::uuid[]) AND {records.LOGGED_IN}"
"""Those of some records that hold a login, each with when it was stored."""


_HOSTED = (
    "SELECT s.id, s.org_id, s.owner_id, t.id, t.wg_id, t.placement_device_id::text, s.created_at FROM hub.session s"
    " JOIN hub.task t ON t.id = s.task_id WHERE s.id = ANY(%s::uuid[]) AND s.depth = 0"
)
"""Of each main session its organization and owner, its task with the workgroup and the device the task names, and when
it was created."""


class _Pool:
    """What serves the hosted orchestrators one call of `pooled` judges, each question read once."""

    def __init__(self, connection: Connection, root_key: bytes) -> None:
        self._connection = connection
        self._platform = platform_state(connection, root_key)
        self._served: dict[tuple[object, ...], dict[str, frozenset[str]]] = {}
        self._own: dict[tuple[UUID, tuple[str, ...]], frozenset[str]] = {}
        self._stored: dict[frozenset[str], dict[str, datetime]] = {}

    def stored(self, found: frozenset[str]) -> dict[str, datetime]:
        """Those of the records `found` that hold a login, each with when it was stored (`_STORED`)."""
        if found not in self._stored:
            self._stored[found] = dict(self._connection.execute(_STORED, (sorted(found),)).fetchall())
        return self._stored[found]

    def served(
        self, org: UUID, owner: UUID, walk: reach.Walk, devices: Mapping[str, frozenset[str]]
    ) -> dict[str, frozenset[str]]:
        """By device of `devices` (each with its features) that runs a hosted orchestrator of the walk's program, as the
        placement asks it (`load.with_type`), the records that serve it there (`reach.hosted_records`): none where no
        organization serves."""
        runtime = None if walk.program is None else combinations.RUNTIME_FEATURES.get(walk.program.program)
        needed: set[str] = set() if runtime is None else {runtime}
        if runtime == AGENT_CODEX:
            needed.add(PROGRAM_SESSIONS)
        runs = tuple(device for device, features in devices.items() if needed <= features)
        if not runs:
            return {}
        key = (org, owner, walk.program, runs)
        if key not in self._served:
            found = reach.hosted_records(self._connection, org, owner, walk, runs, platform=self._platform)
            self._served[key] = {device: found.get(device, frozenset()) for device in runs}
        return self._served[key]

    def own(self, owner: UUID, devices: Iterable[str]) -> frozenset[str]:
        """Those of `devices` that open the owner's own records."""
        asked = tuple(sorted(devices))
        if not asked:
            return frozenset()
        key = (owner, asked)
        if key not in self._own:
            self._own[key] = frozenset(owners_by_device(self._connection, asked, [owner]))
        return self._own[key]


@dataclass(frozen=True)
class Served:
    """What `pooled` finds for a hosted orchestrator an organization of its owner serves."""

    counts: bool
    """A subscription of an organization counts for it."""
    own: frozenset[str] = NO_KINDS
    """While none does, the kinds of its owner's own access that serve it on a device where no organization does."""


def own_kinds(facts: Mapping[str, Any], found: Served | None) -> frozenset[str]:
    """The kinds of its owner's own access that serve the session of `facts`, which `pooled` answered with `found`:
    only those of a device that uses them, for every session it left out (None) all of `serving`. A caller judges the
    credential that was written, and each stored one, by these kinds."""
    return serving(facts) if found is None else found.own


def _kinds_of(program: combinations.Combination | None) -> frozenset[str]:
    """The credential kinds of the program a walk is pinned to (`reach.Walk.program`), None: of the first one."""
    if program is None:
        return frozenset(FIRST_KINDS)
    return frozenset(
        item.credential_kind for item in combinations.ALLOWED if item.further and item.program == program.program
    )


def _own_left(
    pool: _Pool, owner: UUID, by_walk: Sequence[tuple[reach.Walk, dict[str, frozenset[str]]]], logins: Collection[str]
) -> frozenset[str]:
    """The kinds of the owner's own access a hosted orchestrator can use beside what organizations serve (`by_walk`:
    for each program that counts for it, the records by device that runs it): of each program the kinds count while a
    device that runs it, where no organization serves that program, opens the owner's records. A device where an
    organization serves another program with a record that holds a login (`logins`) is none of them: the choice of the
    program takes that one there. One statement for the devices of all programs."""
    busy = {device for _walk, on in by_walk for device, ids in on.items() if not ids.isdisjoint(logins)}
    free = [(walk, {device for device, ids in on.items() if not ids} - busy) for walk, on in by_walk]
    opening = pool.own(owner, set[str]().union(*(devices for _walk, devices in free)))
    return NO_KINDS.union(*(_kinds_of(walk.program) for walk, devices in free if not devices.isdisjoint(opening)))


def pooled(
    connection: Connection, failed: Mapping[UUID, Mapping[str, Any]], *, since_start: bool = False
) -> dict[UUID, Served]:
    """Of the sessions `failed` with their facts (`FACTS`) each hosted orchestrator an organization of its owner serves,
    and whether a subscription of that organization counts for it: any that holds a login (`records.LOGGED_IN`), with
    `since_start` one stored after the session was created. A session left out is judged as every other one
    (`own_kinds`).

    The next attempt may run on another device than the failed one, so every device the task may run on is judged
    (`load.structural_devices`; for a task an operator tied to one device, `load.task_pin`, that one alone), for either
    program, by the rule of the placement and of the access decision there (`reach.hosted_records`): each device alone,
    with its own organizations, features and platform state, and only for records it opens itself. For a session whose
    program the hub chooses again the subscriptions of both programs count, each as for an orchestrator of that program.
    Where no organization serves on one of the devices, a session walks its owner's own accesses there
    (`access.pool_org`): while no subscription of an organization counts, an own login continues it when its kind is one
    of a program such a device runs and opens the owner's records for (`Served.own`, `_own_left`), never one of a
    program that only other devices run.

    It reads nothing without a hosted orchestrator, else a few statements for each however many devices there are; what
    serves an owner in one organization, for one program and the same devices, is read once for all of them. It writes
    nothing: a caller may take the audit lock only later, and a decision writes the prepared candidate rows while it
    holds that lock (`agent_hub.models.candidate_rows.read`)."""
    known = settings.access()
    hosted = [session for session, facts in failed.items() if facts.get("hosted") and _pin(facts) is not None]
    if known is None or not hosted:
        return {}
    rows = connection.execute(_HOSTED, (hosted,)).fetchall()
    tied = load.pinned_tasks(connection, {row[3] for row in rows if row[5] is not None})
    by_wg = load.structural_devices(connection, {row[4] for row in rows})
    pool = _Pool(connection, known.root_key)
    found: dict[UUID, Served] = {}
    for session, org, owner, task, wg, chosen, created in rows:
        walk = reach.walked(connection, task, owner, session)
        if not walk.hosted:
            continue
        devices = {device: has for device, has in by_wg[wg].items() if task not in tied or device == chosen}
        # one of the first program is judged without a pin, as the hub leaves it (`agent_hub.agents.pinning`)
        either = [replace(walk, pinned=pin) for pin in (None, pinning.SECOND)] if _open(failed[session]) else [walk]
        by_walk = [(asked, pool.served(org, owner, asked, devices)) for asked in either]
        serving_here = frozenset[str]().union(*(ids for _walk, on in by_walk for ids in on.values()))
        if not serving_here:
            continue
        logins = pool.stored(serving_here)
        if any(not since_start or stored > created for stored in logins.values()):
            found[session] = Served(True)
        else:
            own = serving(failed[session])
            if walk.pinned is not None and walk.pinned.kind == combinations.SUBSCRIPTION:
                # an organization's subscriptions keep the choice of the program, and the pin its walk, on that kind
                own -= API_KEY_KINDS
            found[session] = Served(False, own & _own_left(pool, owner, by_walk, logins) if own else NO_KINDS)
    return found


@dataclass(frozen=True)
class Waiting:
    """A session without an access: its task's organization and owner, and the kinds that serve it (`serving`)."""

    org: UUID
    owner: UUID
    kinds: frozenset[str]


FURTHER = (
    "SELECT k.id, c.id, c.kind FROM unnest(%s::uuid[], %s::uuid[]) k(id, owner) JOIN hub.session s ON s.id = k.id"
    f" JOIN hub.credential c ON c.owner_id = k.owner AND c.kind = ANY(%s) AND {records.LOGGED_IN}"
    " WHERE NOT %s OR c.updated_at > s.created_at"
)
"""Of each session with its task's owner the owner's records of the asked subscription kinds that hold a login; with the
last value true only those stored after the session was created."""


_PLACED = (
    "SELECT s.id, t.id, d.kind = 'platform' FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    " JOIN hub.device d ON d.id = t.placement_device_id WHERE s.id = ANY(%s::uuid[])"
)
"""Of each session whose task names a device the task and whether that is a platform device."""


def _restricted(connection: Connection, sessions: Iterable[UUID]) -> dict[UUID, bool]:
    """The sessions whose task an operator restricted to one device (`agent_hub.scheduler.load.task_pin`), each with
    whether that is a platform device. The task of any other session may run on either kind of device."""
    placed = connection.execute(_PLACED, (list(sessions),)).fetchall()
    pinned = load.pinned_tasks(connection, {task for _session, task, _platform in placed})
    return {session: platform for session, task, platform in placed if task in pinned}


def _opened(
    connection: Connection, needed: Iterable[tuple[str, str | None]], *, on_platform: bool
) -> set[tuple[str, str | None]]:
    """Of the pairs of an organization and the device feature a record needs (`shared.Release.needs`, None: every device
    opens it) those the organization has a device for: with `on_platform` a platform device, else one that is none, as
    the verdict asked for counts on no other kind. One statement for each feature asked."""
    asked = set(needed)
    found: set[tuple[str, str | None]] = set()
    for feature in sorted({feature for _org, feature in asked}, key=str):
        orgs = {org for org, other in asked if other == feature}
        taking = shared.taking_further(connection, orgs, feature, platform=on_platform, elsewhere=not on_platform)
        found |= {(org, feature) for org in taking}
    return found


def released(connection: Connection, waiting: Mapping[UUID, Waiting], *, since_start: bool = False) -> set[UUID]:
    """The sessions of `waiting` whose task's owner holds a subscription that the release rule gives the task's
    organization (module docstring) and the hub's verdict verifies; with `since_start` one stored after the session was
    created. As the access decision reads it (`access.Facts.platform`), a platform device takes the operator's pool and
    judges a record with the verified platform state, any other device takes the releases that name the organization and
    judges without it: a session counts when a device its task may run on (`_restricted`) takes one the organization has
    a device for (`_opened`). A few statements for all of them, one while no owner holds a subscription that serves the
    session, none while no session takes a subscription."""
    asked = {session: item for session, item in waiting.items() if item.kinds & SUBSCRIPTION_KINDS}
    if not asked:
        return set()
    owners = [item.owner for item in asked.values()]
    kinds = sorted({kind for item in asked.values() for kind in item.kinds & SUBSCRIPTION_KINDS})
    rows = connection.execute(FURTHER, (list(asked), owners, kinds, since_start)).fetchall()
    held = [(session, record) for session, record, kind in rows if kind in asked[session].kinds]
    if not held:
        return set()
    known = settings.access()
    admin_on = known is not None and known.features.enabled(ADMIN_PRIVATE_ACCESSES)
    served = {str(item.org): [str(item.org)] for item in asked.values()}
    for private, orgs in shared.admin_orgs_by(connection, sorted(served), on=admin_on).items():
        served[private] += orgs
    platform = None if known is None else platform_state(connection, known.root_key)
    orgs_asked = sorted({org for orgs in served.values() for org in orgs})
    releases = {item.id: item for item in shared.released_in(connection, orgs_asked, platform, kinds=kinds)}
    only = _restricted(connection, asked) if releases else {}
    found: set[UUID] = set()
    for on_platform, state in ((False, None), (True, platform)):
        to = {key: item.orgs() if on_platform else item.named for key, item in releases.items()}
        given = [
            (session, record)
            for session, record in held
            if session not in found
            and only.get(session, on_platform) is on_platform
            and not set(served[str(asked[session].org)]).isdisjoint(to.get(record, ()))
        ]
        needed = [(str(asked[session].org), releases[record].needs()) for session, record in given]
        opened = _opened(connection, needed, on_platform=on_platform)
        given = [pair for pair, need in zip(given, needed, strict=True) if need in opened]
        records = {(record, asked[session].owner) for session, record in given}
        judged = verdict.of_records(connection, records, state, kinds=kinds) if records else {}
        found |= {session for session, record in given if judged[record] == verdict.VERIFIED}
    return found


def released_to(connection: Connection, task: TaskRow, session_id: UUID, kinds: frozenset[str]) -> bool:
    """`released` for the session of the task that `kinds` serve (`own_kinds`)."""
    return bool(released(connection, {session_id: Waiting(task.org_id, task.owner_id, kinds)}))
