"""The rules, their runs and the offers to start an agent (ADR-906 section 8; work package WM-14).

**Who.** Every member of the organization reads its rules (a rule names no task, invariant 4; D-906-9); only an admin
of the organization saves and archives one (D-906-2, by its recommendation). The person who last saved a rule is the
one whose rights it acts with (`saved_by`, D-906-7): the job checks them at every run (`agent_hub.automation.engine`).

**A rule** (`hub.automation_rule`) is saved whole: `PUT /v1/orgs/{org}/rules/{rule}` creates it under the client's
ID or replaces its trigger, condition, actions and state; each save counts its `version` and makes the caller its
`saved_by`. A save that changes nothing leaves it as it is (its saver too). An archived rule is never saved again
(`409 conflict` `state`). Bounds: `LIVE_MAX` rules per organization that are not archived and `STORED_MAX` in all
(`413 quota_exceeded`, scope `object`). The topic, and every person the rule names, is checked when the rule is saved
(a topic of the organization, active members of the organization); a status is judged at run time, per topic
(ADR-906 section 8).

**The version.** A save may name the version it read (`expected_version`, as the workflows and boards take it: 0
for a new rule, else the stored `version`); another one is `409 version_conflict` with `detail.expected`, the stored
version (0: no rule of that ID), and nothing is written. It is checked before the topic and the people the save
names, so a caller whose copy is stale learns that first. The rule's `version` is the value to compare: every save that
changes the rule counts it up in the same transaction, under the rule's row lock and the organization's configuration
lock, and a save that changes nothing leaves the rule as it is, so equal versions mean an unchanged rule. An archive
does not count it, but an archived rule is never saved again. A save without `expected_version` is not checked: the
web pages and the agent tool of before this rule, during a rolling deploy and until the pages send it, keep their
behaviour.

**The switch** (`POST /v1/orgs/{org}/rules/{rule}/switch`, `switch_rule`) changes the state alone under the version
the caller read (required there): it counts the version like a save, but re-checks nothing of the rule and keeps its
`saved_by`, so a rule naming a person who is no longer a member is switched like any other.

**Runs** (`hub.automation_run`) are listed newest first, per workgroup the reader reads as a member (invariant 2):
neither a page nor its cursor tells of a run on a task of another workgroup.

**Offers** (`hub.automation_offer`): a task has at most one open offer; the person it was made to answers it once
(`403 forbidden` for anybody else; an offer made to nobody, whoever may write the task), `taken` - the person starts
the agent the way every agent is started, with a prompt - or `dismissed`.

Every stored change is an audit row (invariant 5): `rule.put`, `rule.switch` and `rule.archive` of the organization for
the rule, and
`task.offer_answer` of the task.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.automation import catalog
from agent_hub.boards.store import lock_config
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.sessions.taskstate import Actor, audit, lock_task
from agent_hub.tasks.fields import topic_known

Connection = psycopg.Connection[Any]
ENABLED, DISABLED, ARCHIVED = "enabled", "disabled", "archived"
STATES = (ENABLED, DISABLED, ARCHIVED)
LIVE_MAX = 200
"""Rules of an organization that are not archived, at most."""
STORED_MAX = 2000
"""Rules of an organization in all, the archived ones included (invariant 8)."""
VERSION_MAX = 1_000_000
"""A rule's version, at most: the table's check `automation_rule_version` (migration
`20261219174512_automation_rules`). A rule at it is changed no more - a save or switch that would change it is `409
conflict` `version_exhausted` before anything is audited or written; one that changes nothing still answers."""


def _countable(held: Sequence[Any]) -> int:
    """The version a change of the rule `held` stores, refused once the stored one is the highest."""
    if int(held[8]) >= VERSION_MAX:
        raise HubError("conflict", detail={"reason": "version_exhausted"})
    return int(held[8]) + 1


LIST_DEFAULT, LIST_MAX = 50, 200
RUNS_DEFAULT, RUNS_MAX = 50, 200
RUNS_TOTAL_MAX = 10_000
"""The most runs the total of a rule's runs in one workgroup counts exactly: the count reads at most one run more, so a
total of `RUNS_TOTAL_MAX` + 1 says "more than `RUNS_TOTAL_MAX`" (the contract's `maximum`)."""
OFFERS_DEFAULT, OFFERS_MAX = 20, 200
OPEN, TAKEN, DISMISSED = "open", "taken", "dismissed"
ANSWERS = (TAKEN, DISMISSED)
_RULE = (
    "id, org_id, topic_id, trigger, trigger_field, condition, actions, state, version, saved_by, saved_at,"
    " created_by, created_at, archived_by, archived_at"
)
_RUN = "id, rule_id, rule_version, task_id, trigger, outcome, depth, at"
_OFFER = "id, rule_id, run_id, task_id, offered_to, created_at, state, answered_by, answered_at"


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def _id(value: Any) -> str | None:
    return None if value is None else str(value)


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def rule_json(row: Sequence[Any]) -> dict[str, Any]:
    """A stored rule in the form of the API (`automation_rule`)."""
    (rule, org, topic, trigger, field, condition, actions, state, version, saved_by, saved_at, created_by, created_at,
     archived_by, archived_at) = row  # fmt: skip
    kind: dict[str, Any] = {"kind": trigger}
    if field is not None:
        kind["field"] = field
    return {
        "rule_id": str(rule),
        "org_id": str(org),
        "topic_id": _id(topic),
        "trigger": kind,
        "condition": condition,
        "actions": actions,
        "state": state,
        "version": version,
        "saved_by": str(saved_by),
        "saved_at": format_time(saved_at),
        "created_by": str(created_by),
        "created_at": format_time(created_at),
        "archived_by": _id(archived_by),
        "archived_at": _time(archived_at),
    }


def run_json(row: Sequence[Any]) -> dict[str, Any]:
    """A stored run in the form of the API (`automation_run`): no chain ID and no person it acted as - a run names no
    task but its own (invariant 4)."""
    run, rule, version, task, trigger, outcome, depth, at = row
    return {
        "run_id": str(run),
        "rule_id": str(rule),
        "rule_version": version,
        "task_id": str(task),
        "trigger": trigger,
        "outcome": outcome,
        "depth": depth,
        "at": format_time(at),
    }


def offer_json(row: Sequence[Any]) -> dict[str, Any]:
    """A stored offer in the form of the API (`automation_offer`)."""
    offer, rule, run, task, offered_to, created_at, state, answered_by, answered_at = row
    return {
        "offer_id": str(offer),
        "rule_id": str(rule),
        "run_id": str(run),
        "task_id": str(task),
        "offered_to": _id(offered_to),
        "created_at": format_time(created_at),
        "state": state,
        "answered_by": _id(answered_by),
        "answered_at": _time(answered_at),
    }


def _org_audit(
    connection: Connection, user: UUID, action: str, place: tuple[UUID, UUID], now: datetime, **detail: Any
) -> int:
    """One audit row of the organization for a change of a rule (`place`: the organization and the rule; IDs, codes
    and numbers only); its `seq`."""
    org, rule = place
    return append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=org,
            target_kind="rule",
            target_id=str(rule),
            detail=detail,
        ),
    ).seq


def find(connection: Connection, org: UUID, rule: UUID, lock: str = "") -> tuple[Any, ...] | None:
    """The stored rule of the organization (None for none), `lock` e.g. ` FOR UPDATE`."""
    return connection.execute(
        f"SELECT {_RULE} FROM hub.automation_rule WHERE id = %s AND org_id = %s{lock}", (rule, org)
    ).fetchone()


def list_rules(
    connection: Connection,
    user: UUID,
    org: UUID,
    *,
    topic: UUID | None,
    archived: bool,
    before: UUID | None,
    limit: int,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/rules?topic&archived&before&limit`: the rules of the organization, newest ID first - those
    of one topic and those of the whole organization when `topic` is named -, the archived ones only with `archived`;
    at most `limit`, with the cursor of the next page.

    Every page names the figures of its scope (`figures`: the rules switched on, switched off and archived - the
    organization's, or the topic's with the organization's -, and `live`, those of the scope not archived) and
    whether the organization holds as many rules as it may (`full`: a new rule is refused, as `_quota` counts), and
    which bound refuses it (`full_reason`: `live`, the `LIVE_MAX` rules not archived, which archiving one frees;
    `stored`, the `STORED_MAX` rules in all, which archiving cannot free - also when both are reached; null while
    neither is). The figures and the rows are one statement, so they count the same state of the rules (ADR-906
    invariant 7); the count reads at most `STORED_MAX` + 1 rows of the organization, which the bound of a new rule keeps
    it below (invariant 8)."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    clauses = ["org_id = %(org)s", "state <> 'archived'" if not archived else "state = 'archived'"]
    values: dict[str, Any] = {"org": org, "limit": limit + 1, "bound": STORED_MAX + 1}
    scoped = "true"
    if topic is not None:
        clauses.append("(topic_id = %(topic)s OR topic_id IS NULL)")
        scoped = "(topic_id = %(topic)s OR topic_id IS NULL)"
        values["topic"] = topic
    if before is not None:
        clauses.append("id < %(before)s")
        values["before"] = before
    columns = ", ".join(f"r.{name.strip()}" for name in _RULE.split(","))
    rows = connection.execute(
        "SELECT f.enabled, f.disabled, f.archived, f.scope_live, f.live, f.stored, "
        + columns
        + " FROM (SELECT count(*) FILTER (WHERE state = 'enabled' AND "
        + scoped
        + ") AS enabled, count(*) FILTER (WHERE state = 'disabled' AND "
        + scoped
        + ") AS disabled, count(*) FILTER (WHERE state = 'archived' AND "
        + scoped
        + ") AS archived, count(*) FILTER (WHERE state <> 'archived' AND "
        + scoped
        + ") AS scope_live, count(*) FILTER (WHERE state <> 'archived') AS live, count(*) AS stored"
        " FROM (SELECT state, topic_id FROM hub.automation_rule WHERE org_id = %(org)s LIMIT %(bound)s) AS s) AS f"
        f" LEFT JOIN LATERAL (SELECT {_RULE} FROM hub.automation_rule WHERE {' AND '.join(clauses)}"
        " ORDER BY id DESC LIMIT %(limit)s) AS r ON true ORDER BY r.id DESC",
        values,
    ).fetchall()
    enabled, disabled, archived_count, scope_live, live, stored = (int(value) for value in rows[0][:6])
    found = [row[6:] for row in rows if row[6] is not None]
    page = found[:limit]
    more = len(found) > limit
    bound = _bound(live, stored)
    return {
        "rules": [rule_json(row) for row in page],
        "next_before": str(page[-1][0]) if more else None,
        # `live`: the scope's rules that are not archived, the total of its list of live rules - counted here, so a
        # reader never adds the two figures up (ADR-906 invariant 7)
        "figures": {"enabled": enabled, "disabled": disabled, "archived": archived_count, "live": scope_live},
        "full": bound is not None,
        "full_reason": bound[0] if bound is not None else None,
    }


def _bound(live: int, stored: int) -> tuple[str, int, int] | None:
    """The bound that refuses a new rule, as its name, limit and usage - the one decision of `full_reason` and of
    `_quota`: `stored` before `live`, since archiving a rule frees no place among all; null while neither is reached."""
    if stored >= STORED_MAX:
        return "stored", STORED_MAX, stored
    if live >= LIVE_MAX:
        return "live", LIVE_MAX, live
    return None


def get_rule(connection: Connection, user: UUID, org: UUID, rule: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/rules/{rule}`."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    found = find(connection, org, rule)
    if found is None:
        raise HubError("not_found")
    return {"rule": rule_json(found)}


def _check_names(connection: Connection, org: UUID, topic: UUID | None, spec: catalog.Spec) -> None:
    """The topic and the people a rule names, against the organization (module docstring)."""
    if topic is not None and not topic_known(connection, org, topic):
        raise _invalid("/topic_id")
    for pointer, person in catalog.people(spec):
        if rights.org_role(connection, org, person) not in ("admin", "member"):
            raise _invalid(pointer)


def _quota(connection: Connection, org: UUID) -> None:
    """`LIVE_MAX` and `STORED_MAX` for a new rule (module docstring): refused with the bound `_bound` names, the same
    the list names as `full_reason`."""
    live, stored = cast(
        tuple[int, int],
        connection.execute(
            "SELECT count(*) FILTER (WHERE state <> 'archived'), count(*) FROM"
            " (SELECT state FROM hub.automation_rule WHERE org_id = %s LIMIT %s) r",
            (org, STORED_MAX + 1),
        ).fetchone(),
    )
    bound = _bound(live, stored)
    if bound is not None:
        _reason, limit, used = bound
        raise HubError("quota_exceeded", detail={"quota": {"scope": "object", "limit": limit, "used": used}})


def put_rule(
    connection: Connection,
    user: UUID,
    org: UUID,
    rule: UUID,
    *,
    topic: UUID | None,
    spec: catalog.Spec,
    enabled: bool,
    now: datetime,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/rules/{rule}` (module docstring; `expected_version`: "The version")."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    # the organization's lock of its configuration (`agent_hub.workitems.store.LOCK_ORDER`, the writes of
    # configuration): the bounds are counted under it, so two saves at once never pass them together
    lock_config(connection, org)
    state = ENABLED if enabled else DISABLED
    held = connection.execute(
        f"SELECT {_RULE} FROM hub.automation_rule WHERE id = %s FOR NO KEY UPDATE", (rule,)
    ).fetchone()
    if held is not None and held[1] != org:
        # the ID is taken by a rule of another organization: told like any taken ID, never which one
        raise HubError("id_conflict")
    stored_version = 0 if held is None else int(held[8])
    if expected_version is not None and expected_version != stored_version:
        # checked under the rule's row lock and the organization's configuration lock: of two saves that read the
        # same version, the second one finds the first one's version and is refused, nothing of it written
        raise HubError("version_conflict", detail={"expected": stored_version})
    # the names after the version: a caller whose copy is stale learns that first, whatever else its save names
    _check_names(connection, org, topic, spec)
    detail = {
        "topic_id": _id(topic),
        "trigger": spec.trigger,
        "trigger_field": spec.field,
        "state": state,
        "actions": len(spec.actions),
    }
    if held is None:
        _quota(connection, org)
        # the save's own audit row is the rule's start: it runs on later events only (`since_seq`, the module
        # docstring); an ID another organization took meanwhile is the same answer as one it held (`id_conflict`)
        since = _org_audit(connection, user, "rule.put", (org, rule), now, version=1, created=True, **detail)
        stored = connection.execute(
            "INSERT INTO hub.automation_rule (id, org_id, topic_id, trigger, trigger_field, condition, actions, state,"
            " version, saved_by, saved_at, created_by, created_at, since_seq) VALUES"
            " (%s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id",
            (rule, org, topic, spec.trigger, spec.field, Jsonb(spec.condition), Jsonb(spec.actions), state, user, now,
             user, now, since),
        ).fetchone()  # fmt: skip
        if stored is None:
            raise HubError("id_conflict")
        return {"rule": rule_json(cast(tuple[Any, ...], find(connection, org, rule)))}
    if held[7] == ARCHIVED:
        raise HubError("conflict", detail={"reason": "state"})
    same = (held[2], held[3], held[4], held[5], held[6], held[7]) == (
        topic,
        spec.trigger,
        spec.field,
        spec.condition,
        spec.actions,
        state,
    )
    if same:
        unchanged()
        return {"rule": rule_json(held)}
    version = _countable(held)
    since = _org_audit(connection, user, "rule.put", (org, rule), now, version=version, created=False, **detail)
    connection.execute(
        "UPDATE hub.automation_rule SET topic_id = %s, trigger = %s, trigger_field = %s, condition = %s, actions = %s,"
        " state = %s, version = %s, saved_by = %s, saved_at = %s, since_seq = %s WHERE id = %s",
        (topic, spec.trigger, spec.field, Jsonb(spec.condition), Jsonb(spec.actions), state, version, user, now, since,
         rule),
    )  # fmt: skip
    return {"rule": rule_json(cast(tuple[Any, ...], find(connection, org, rule)))}


def archive_rule(connection: Connection, user: UUID, org: UUID, rule: UUID, *, now: datetime) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/rules/{rule}/archive`: the rule runs no more and is listed only among the archived ones;
    archiving an archived rule changes nothing."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    held = find(connection, org, rule, " FOR NO KEY UPDATE")
    if held is None:
        raise HubError("not_found")
    if held[7] == ARCHIVED:
        unchanged()
        return {"rule": rule_json(held)}
    connection.execute(
        "UPDATE hub.automation_rule SET state = 'archived', archived_by = %s, archived_at = %s WHERE id = %s",
        (user, now, rule),
    )
    _org_audit(connection, user, "rule.archive", (org, rule), now)
    return {"rule": rule_json(cast(tuple[Any, ...], find(connection, org, rule)))}


def switch_rule(
    connection: Connection,
    user: UUID,
    org: UUID,
    rule: UUID,
    *,
    enabled: bool,
    expected_version: int,
    now: datetime,
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/rules/{rule}/switch` `{enabled, expected_version}`: the rule's switch alone, under the
    version the caller read. Unlike a save it re-checks nothing of the rule: neither its topic nor the people it names,
    so a rule naming a person who is no longer a member is switched off - and on - like any other. Switched on, such a
    rule runs as the job runs it (`agent_hub.automation.engine`): a notice to that person reaches nobody, because only
    readers of the task's workgroup are told; an assignment to that person is refused at its action and the run is
    recorded `skipped`; a condition whose actor is that person matches no later change.

    Under the organization's configuration lock and the rule's row lock, as a save: another stored version is `409
    version_conflict` with `detail.expected`, an archived rule `409 conflict` `state`, an unknown one `404`; the switch
    as it stands changes nothing and keeps the version. A change counts the version up, moves the rule's start to its
    own audit row (`since_seq`: a rule switched on acts on later events only, as a saved one) and keeps `saved_by`:
    the rule acts with the rights of its last saver, never of the person who switched it."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    lock_config(connection, org)
    held = find(connection, org, rule, " FOR NO KEY UPDATE")
    if held is None:
        raise HubError("not_found")
    if expected_version != int(held[8]):
        raise HubError("version_conflict", detail={"expected": int(held[8])})
    if held[7] == ARCHIVED:
        raise HubError("conflict", detail={"reason": "state"})
    state = ENABLED if enabled else DISABLED
    if held[7] == state:
        unchanged()
        return {"rule": rule_json(held)}
    version = _countable(held)
    since = _org_audit(connection, user, "rule.switch", (org, rule), now, version=version, state=state)
    connection.execute(
        "UPDATE hub.automation_rule SET state = %s, version = %s, since_seq = %s WHERE id = %s",
        (state, version, since, rule),
    )
    return {"rule": rule_json(cast(tuple[Any, ...], find(connection, org, rule)))}


def _page(rows: Sequence[Sequence[Any]], limit: int, shape: Any) -> tuple[list[dict[str, Any]], str | None]:
    page = rows[:limit]
    more = len(rows) > limit
    return [shape(row) for row in page], (str(page[-1][0]) if more and page else None)


def _before(before: UUID | None) -> tuple[str, dict[str, Any]]:
    """The keyset of a page: the IDs below `before`. A run's and an offer's ID is a UUIDv7 of the hub's clock, so the
    order of the IDs is the order of their times; the cursor is a position, not a row the hub looks up, so a cursor
    of a run the caller cannot read tells nothing of it (invariant 2)."""
    if before is None:
        return "", {}
    return " AND id < %(before)s", {"before": before}


def rule_runs(
    connection: Connection, user: UUID, org: UUID, rule: UUID, *, workgroup: UUID, before: UUID | None, limit: int
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/rules/{rule}/runs?workgroup&before&limit`: the runs of the rule on the tasks of one
    workgroup of the organization the caller reads as a member, newest first (module docstring). A workgroup the
    caller does not read, of another organization or unknown is `404 not_found` alike (invariant 2).

    One statement whatever the organization holds: one range of the index `automation_run_rule` (`rule_id`, `wg_id`,
    `id` DESC), the workgroup's ID a value the planner sees (never prepared: with a workgroup as a parameter the planner
    took the primary key backwards and read every run of the rule for a workgroup that had none, 307,000 buffers). A
    list over every workgroup the caller reads cost one probe per workgroup (400 workgroups: up to 135.9 ms), a cost
    that grew with the data (ADR-1191).

    Every page names the total of the rule's runs in the workgroup (`total`), the same on every page: counted in the
    same statement as the rows, so both count the same runs, and bounded - the count reads at most `RUNS_TOTAL_MAX` + 1
    entries of the same index range, so `RUNS_TOTAL_MAX` + 1 says "more than `RUNS_TOTAL_MAX`" (ADR-906 invariant 7:
    a reader names the hub's figure and counts nothing of its own)."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    if find(connection, org, rule) is None:
        raise HubError("not_found")
    if rights.wg_org(connection, workgroup) != org or rights.wg_access(connection, workgroup, user) is None:
        raise HubError("not_found")
    page, values = _before(before)
    # in a savepoint of its own, so the setting ends with the statement (`RUNS_PINNED`; the pattern of
    # `agent_hub.subscriptions.shared.pinned`)
    with connection.transaction():
        connection.execute(RUNS_PINNED)
        rows = connection.execute(
            rule_runs_sql(page),
            {"rule": rule, "wg": workgroup, "limit": limit + 1, "bound": RUNS_TOTAL_MAX + 1, **values},
            prepare=False,
        ).fetchall()
        connection.execute("SET LOCAL enable_sort TO DEFAULT")
    total = int(rows[0][0])
    # the page's rows in their order (newest first), whatever order the join hands them on in
    found = sorted((row[1:] for row in rows if row[1] is not None), key=lambda row: row[0], reverse=True)
    runs, after = _page(found, limit, run_json)
    return {"runs": runs, "next_before": after, "total": total}


RUNS_PINNED = "SET LOCAL enable_sort = off"
"""The setting `rule_runs_sql` runs with: the plan held to the range of `automation_run_rule`, the one path that gives
its order without a sort. The page's `LIMIT` of at most 201 rows makes that range the cheapest plan anyway; the count's
`LIMIT` of `RUNS_TOTAL_MAX` + 1 does not: priced as up to 10,001 reads of the table, a scan of the whole table with a
sort of its matches looks cheaper, which reads every run of every rule (the planner's choice in
`tests/platform/hub/automation/test_store.py`, `test_the_runs_of_a_workgroup_whose_runs_are_older_read_their_own_range`;
REVIEW.md E-87: every read of a call by an index)."""


def rule_runs_sql(page: str) -> str:
    """The statement of `rule_runs`: the bounded total of the rule's runs in the workgroup and one page of them, both
    one range of the index `automation_run_rule` (`rule_id`, `wg_id`, `id` DESC) - the count a single row the page's
    rows are joined to laterally, so an empty page still answers its total.

    Ordered by `id DESC` with `rule_id = ` and `wg_id = `, the planner took the primary key backwards and filtered,
    which reads every newer run of the table for a workgroup whose runs are older than most (hub-call inventory
    V-PR2285: 204.5 ms at 500,000 runs). Naming the index's columns in the order is not enough: a column bound to one
    value by `=` leaves the order, which then is `id DESC` again. Bound by `= ANY` of a one-element array the rule stays
    in the order (the same rows, the same order), and an order by the rule, then `id DESC`, is one only that index
    gives - its first column an array condition, which keeps a btree's order - so the primary key would need a sort of
    every match. The workgroup stays bound by `=`: an array condition on the second column would end the index's
    order. The count binds them alike, in the same order, and reads at most `%(bound)s` entries of that range: without
    the order the planner may take a scan of the table that stops after `%(bound)s` matches, which reads every other
    run before them when the rule's runs in the workgroup lie at its end - the same trap as the page's."""
    where = "rule_id = ANY(ARRAY[%(rule)s]::uuid[]) AND wg_id = %(wg)s"
    order = "ORDER BY rule_id, wg_id, id DESC"
    columns = ", ".join(f"r.{name.strip()}" for name in _RUN.split(","))
    return (
        f"SELECT t.total, {columns} FROM (SELECT count(*) AS total FROM (SELECT 1 FROM hub.automation_run"
        f" WHERE {where} {order} LIMIT %(bound)s) AS c) AS t LEFT JOIN LATERAL (SELECT {_RUN} FROM hub.automation_run"
        f" WHERE {where}{page} {order} LIMIT %(limit)s) AS r ON true"
    )


def task_runs(
    connection: Connection, task: Any, *, before: UUID | None, limit: int, oldest: bool = False
) -> dict[str, Any]:
    """`GET /v1/tasks/{task}/rule-runs?before&limit&sort`: the runs of every rule on a task the caller reads (the route
    checked `task:read`), newest first or with `oldest` the other way round (`automation_run_task`, read forwards or
    backwards); `next_before` is the ID of the page's last run."""
    side, way = (">", "ASC") if oldest else ("<", "DESC")
    page = "" if before is None else f" AND id {side} %(before)s"
    rows = connection.execute(
        f"SELECT {_RUN} FROM hub.automation_run WHERE task_id = %(task)s{page} ORDER BY id {way} LIMIT %(limit)s",
        {"task": task.id, "limit": limit + 1, "before": before},
    ).fetchall()
    runs, after = _page(rows, limit, run_json)
    return {"runs": runs, "next_before": after}


def task_offers(connection: Connection, task: Any, *, before: UUID | None, limit: int) -> dict[str, Any]:
    """`GET /v1/tasks/{task}/offers?before&limit`: the offers on a task the caller reads, newest first."""
    page, values = _before(before)
    rows = connection.execute(
        f"SELECT {_OFFER} FROM hub.automation_offer WHERE task_id = %(task)s{page} ORDER BY id DESC LIMIT %(limit)s",
        {"task": task.id, "limit": limit + 1, **values},
    ).fetchall()
    offers, after = _page(rows, limit, offer_json)
    return {"offers": offers, "next_before": after}


def answer_offer(
    connection: Connection, user: UUID, task_id: UUID, offer: UUID, answer: str, *, now: datetime
) -> dict[str, Any]:
    """`POST /v1/tasks/{task}/offers/{offer}/answer {answer}` on a task the caller may write (the route checked the
    right): an open offer is answered once; an answered one is `409 conflict` `state`. Starting nothing: a `taken`
    offer is followed by the person's own prompt."""
    task = lock_task(connection, task_id)
    if task is None:
        raise HubError("not_found")
    held = connection.execute(
        f"SELECT {_OFFER} FROM hub.automation_offer WHERE id = %s AND task_id = %s FOR NO KEY UPDATE",
        (offer, task_id),
    ).fetchone()
    if held is None:
        raise HubError("not_found")
    if held[6] != OPEN:
        # answered, or lapsed: nobody answers it any more
        raise HubError("conflict", detail={"reason": "state"})
    if held[4] is not None and held[4] != user:
        # the person the offer was made to answers it (ADR-906 section 8); an offer to nobody (no person of the task
        # wrote it then) is answered by whoever may write the task
        raise HubError("forbidden")
    connection.execute(
        "UPDATE hub.automation_offer SET state = %s, answered_by = %s, answered_at = %s WHERE id = %s",
        (answer, user, now, offer),
    )
    audit(
        connection,
        Actor("user", user),
        "task.offer_answer",
        task,
        now,
        detail={"offer_id": str(offer), "rule_id": str(held[1]), "outcome": answer},
    )
    found = connection.execute(f"SELECT {_OFFER} FROM hub.automation_offer WHERE id = %s", (offer,)).fetchone()
    return {"offer": offer_json(cast(tuple[Any, ...], found))}
