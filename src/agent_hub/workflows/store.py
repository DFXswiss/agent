"""The configuration of work management that ADR-906 section 1 decides (work package WM-02): the workflows of an
organization with their statuses and transitions, its resolutions and the workflow a topic uses.

The hub holds IDs, codes, numbers and times only (`hub.workflow`, `hub.workflow_status`, `hub.workflow_transition`,
`hub.resolution`, `hub.topic_workflow`); every name is sealed in an event of the organization (`workflow.profile`,
`resolution.profile`). Reading needs `org:member`, configuring `org:admin` (open decision D-906-2, built by its
recommendation). Nothing is deleted: a workflow, a status, a transition and a resolution are archived.

- **A workflow** is written whole: `put_workflow` takes every status and transition the workflow has, in their
  order (the position is the place in the list), with client-chosen UUIDv7 IDs, and `expected_version` - 0 creates
  it, otherwise the stored version (`409 version_conflict` with `detail.expected`, the stored version). Set once: a
  status's category and whether it is the default status of its category, a transition's two ends. Exactly one
  default status per category is named when the workflow is created; it is never archived. A stored status or
  transition the body leaves out is refused; it is archived by `archived: true` and comes back by `archived: false`.
- **A status that goes** (ADR-906 section 1; the container rule of section 12, invariant 1): the body may name
  `move_to`, a live status of the same category, else the default status of that category takes over; the hub
  stores it with the archived status (`move_to`, `archived_by`). In the same transaction the hub archives the live
  transitions from and to the status and records the move of the tasks that hold it in every topic that uses the
  workflow - also the tasks the admin cannot read or write -, which the job `workflows.moves` carries out in small
  steps after the request (`agent_hub.workflows.moves`, inventory V-PR2190-b): the request moves no task. Until its step
  a task still names the archived status, which takes no new task and which the workflow read answers with
  `archived_at`; its category never changes. Each moved task gets one audit row `task.fields` with `status_id`,
  `from_status_id` and `cause` `status_archived`, with the admin of the change as its actor; the answer names no task
  and no number of tasks.
- **A topic's workflow** (`put_topic_workflow`): the topic uses a live workflow of its organization or, with null,
  the built-in default workflow. `mapping` names for statuses of the old workflow the live status of the same category
  of the new one that takes over; a status it does not name is taken over by the default status of its category. The
  hub stores the mapping with the topic and records the move of every task of the topic that holds an own status of
  the old configuration, as above (`cause` `workflow_change`), carried out by the job. A task's category never changes
  by configuration.
- **Bounds** (invariant 8): `LIVE_*` live and `STORED_*` stored objects, archived ones included. Beyond a bound of live
  objects `413 quota_exceeded` (`detail.quota`, scope `org` for workflows and resolutions, `workflow` for statuses and
  transitions, with the pointer of the list); the stored statuses and transitions of a workflow are the bounds of the
  request's lists. The stored bounds keep the sealed `workflow.profile`, which names every stored status and
  transition, within the event size limit (invariant 9).
- **Locks.** A write of a workflow holds its row `FOR UPDATE` from its first statement, a change of a topic's
  workflow the rows of both workflows; a status change of a task holds the workflow's row `FOR SHARE`
  (`agent_hub.workflows.status`), so a task never enters a status that is being archived. A step of the job
  `workflows.moves` holds its topic's row and its workflow's row `FOR SHARE` until its commit: a change of that topic
  or workflow waits for the step's commit under the organization's lock (inventory M-PR2190).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.boards import store as boards
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import is_uuid7
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.tasks.fields import STATUSES, topic_known
from agent_hub.workflows import conditions
from agent_hub.workflows import moves as topic_moves

Connection = psycopg.Connection[Any]
CATEGORIES = STATUSES
"""The three categories of a status: the three status codes of a task (ADR-107, ADR-906 section 1)."""
LIVE_WORKFLOWS, STORED_WORKFLOWS = 50, 200
LIVE_STATUSES, STORED_STATUSES = 30, 100
LIVE_TRANSITIONS, STORED_TRANSITIONS = 200, 400
LIVE_RESOLUTIONS, STORED_RESOLUTIONS = 20, 100
POSITION_MAX = 9999
"""The largest position of a resolution in its list."""
TOPICS_DEFAULT, TOPICS_MAX = 50, 200
"""The topics one page of `GET /v1/orgs/{org}/topics/work` answers."""
TOPICS_TOTAL_MAX = 1001
"""The highest `total` of every topic of an organization (`all=true`): the count ends there, so its cost has an end as
well. It is lower than that of the other lists, because a topic costs a probe of the index and, until the table is
vacuumed, the read of a row (#2893)."""
CONFIG_LOCK = 742180906
"""The advisory lock per organization under which its workflows and resolutions are counted against their bounds. A
step of the job `workflows.moves` does not take it: it holds its topic's configuration rows `FOR SHARE`
(`agent_hub.workflows.moves`), and a change of that topic or workflow, which takes this lock first and those rows
after it, waits for the step's commit with this lock held. The lock is taken first as before: taken after the rows,
`put_workflow` (the workflow's row, then its topics' rows) and `put_topic_workflow` (the topic's row, then the
workflows' rows) would wait for each other. Every change writes an audit row, which waits for the global audit lock
like every audited write (`agent_hub.audit.chain`)."""
STATUS_ARCHIVED, WORKFLOW_CHANGE = topic_moves.STATUS_ARCHIVED, topic_moves.WORKFLOW_CHANGE
"""`cause` of the audit row of a task the hub moved as the consequence of a change of configuration."""


@dataclass(frozen=True)
class StatusSpec:
    """One status of a `put_workflow` request."""

    id: UUID
    category: str
    default: bool = False
    archived: bool = False
    move_to: UUID | None = None


@dataclass(frozen=True)
class TransitionSpec:
    """One transition of a `put_workflow` request (`source` None: from every status)."""

    id: UUID
    source: UUID | None
    target: UUID
    conditions: tuple[str, ...] = ()
    archived: bool = False


def _invalid(*pointers: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": list(pointers)})


def _quota(scope: str, limit: int, used: int, pointer: str | None = None) -> HubError:
    detail: dict[str, Any] = {"quota": {"scope": scope, "limit": limit, "used": used}}
    if pointer is not None:
        detail["pointers"] = [pointer]
    return HubError("quota_exceeded", detail=detail)


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def _audit(
    connection: Connection,
    user: UUID,
    action: str,
    target: tuple[str, UUID],
    *,
    org: UUID,
    now: datetime,
    **detail: Any,
) -> None:
    """One audit row of the organization for a change of its configuration (codes, IDs and numbers only)."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=org,
            target_kind=target[0],
            target_id=str(target[1]),
            detail=detail,
        ),
    )


def _lock_org(connection: Connection, org: UUID) -> None:
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (CONFIG_LOCK, str(org)))


def _count(connection: Connection, statement: str, params: Sequence[Any]) -> int:
    return cast(tuple[int], connection.execute(statement, params).fetchone())[0]


# --- reads ---

_HEAD = (
    "w.id, w.version, w.created_by, w.created_at, w.archived_at,"
    " COALESCE(s.live, 0), COALESCE(r.live, 0), COALESCE(u.topics, 0) FROM hub.workflow w"
    " LEFT JOIN (SELECT workflow_id, count(*) AS live FROM hub.workflow_status WHERE org_id = %s"
    " AND archived_at IS NULL GROUP BY workflow_id) s ON s.workflow_id = w.id"
    " LEFT JOIN (SELECT workflow_id, count(*) AS live FROM hub.workflow_transition WHERE org_id = %s"
    " AND archived_at IS NULL GROUP BY workflow_id) r ON r.workflow_id = w.id"
    " LEFT JOIN (SELECT workflow_id, count(*) AS topics FROM hub.topic_workflow WHERE org_id = %s"
    " AND workflow_id IS NOT NULL GROUP BY workflow_id) u ON u.workflow_id = w.id"
)
"""The columns of a workflow's head with its three numbers, each counted once per organization and joined - no
sub-select is run per workflow (ADR-086). Its three parameters are the organization."""


def _head_json(row: tuple[Any, ...]) -> dict[str, Any]:
    workflow_id, version, created_by, created_at, archived_at, statuses, transitions, topics = row
    return {
        "workflow_id": str(workflow_id),
        "version": version,
        "created_by": str(created_by),
        "created_at": format_time(created_at),
        "archived_at": _time(archived_at),
        "live_statuses": statuses,
        "live_transitions": transitions,
        "topics": topics,
    }


def list_workflows(connection: Connection, user: UUID, org: UUID, *, archived: bool) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/workflows`: the live workflows of the organization, with `archived` the archived ones as
    well, newest first (by ID); each with the hub's numbers of its live statuses and transitions and of the topics
    that use it. The stored bound keeps the answer whole."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    live = "" if archived else " AND w.archived_at IS NULL"
    found = connection.execute(
        f"SELECT {_HEAD} WHERE w.org_id = %s{live} ORDER BY w.id DESC LIMIT %s",
        (org, org, org, org, STORED_WORKFLOWS),
    ).fetchall()
    return {"workflows": [_head_json(row) for row in found]}


def _statuses(connection: Connection, workflow: UUID, lock: str = "") -> list[tuple[Any, ...]]:
    return connection.execute(
        "SELECT id, category, category_default, archived_at FROM hub.workflow_status WHERE workflow_id = %s"
        f" ORDER BY position, id{lock}",
        (workflow,),
    ).fetchall()


def _transitions(connection: Connection, workflow: UUID, lock: str = "") -> list[tuple[Any, ...]]:
    return connection.execute(
        "SELECT id, from_status_id, to_status_id, conditions, archived_at FROM hub.workflow_transition"
        f" WHERE workflow_id = %s ORDER BY position, id{lock}",
        (workflow,),
    ).fetchall()


def workflow_json(connection: Connection, org: UUID, workflow: UUID) -> dict[str, Any] | None:
    """A workflow of the organization with every stored status and transition in their order, archived ones with
    their `archived_at`; None for an unknown one."""
    head = connection.execute(
        f"SELECT {_HEAD} WHERE w.id = %s AND w.org_id = %s", (org, org, org, workflow, org)
    ).fetchone()
    if head is None:
        return None
    statuses = [
        {
            "status_id": str(status_id),
            "category": category,
            "category_default": default,
            "archived_at": _time(archived_at),
        }
        for status_id, category, default, archived_at in _statuses(connection, workflow)
    ]
    transitions = [
        {
            "transition_id": str(transition_id),
            "from_status_id": None if source is None else str(source),
            "to_status_id": str(target),
            "conditions": list(codes),
            "archived_at": _time(archived_at),
        }
        for transition_id, source, target, codes, archived_at in _transitions(connection, workflow)
    ]
    return {**_head_json(head), "statuses": statuses, "transitions": transitions}


def get_workflow(connection: Connection, user: UUID, org: UUID, workflow: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/workflows/{workflow}` (`404 not_found` for an unknown workflow)."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    found = workflow_json(connection, org, workflow)
    if found is None:
        raise HubError("not_found")
    return {"workflow": found}


# --- a workflow written whole ---


def _lock_workflow(connection: Connection, workflow: UUID) -> tuple[UUID, int, datetime | None] | None:
    """`(org, version, archived_at)` of the workflow, its row held `FOR UPDATE`; None for an unknown one."""
    found: tuple[UUID, int, datetime | None] | None = connection.execute(
        "SELECT org_id, version, archived_at FROM hub.workflow WHERE id = %s FOR UPDATE", (workflow,)
    ).fetchone()
    return found


def _check_ids(ids: Sequence[UUID], pointer: str) -> None:
    """Every ID is a UUIDv7 and stands once in its list (`400 request_invalid` at the list otherwise)."""
    if len(set(ids)) != len(ids) or not all(is_uuid7(str(found)) for found in ids):
        raise _invalid(pointer)


def _foreign(connection: Connection, table: str, workflow: UUID, ids: Sequence[UUID]) -> bool:
    """Whether one of `ids` is stored in `table` under another workflow (`table` is a constant of this module)."""
    found = connection.execute(
        f"SELECT 1 FROM hub.{table} WHERE id = ANY(%s) AND workflow_id <> %s LIMIT 1", (list(ids), workflow)
    ).fetchone()
    return found is not None


def _check_statuses(
    statuses: Sequence[StatusSpec],
    stored: Mapping[UUID, tuple[Any, ...]],
    *,
    created: bool,
    moves: Mapping[UUID, UUID | None] | None = None,
) -> dict[UUID, UUID | None]:
    """The form of the statuses of a request against the stored ones (`400 request_invalid` with the pointer); the
    statuses the request archives, each with the status that takes over (None: the default status of its category).
    `moves`: the stored successor of each archived status - a status that stays archived may name it again, as a
    client sends back what it read (the request is the whole workflow); another one is refused, because the tasks of
    an archived status have their successor already."""
    moves = moves or {}
    _check_ids([spec.id for spec in statuses], "/statuses")
    if not set(stored) <= {spec.id for spec in statuses}:
        raise _invalid("/statuses")
    by_id = {spec.id: spec for spec in statuses}
    going: dict[UUID, UUID | None] = {}
    for index, spec in enumerate(statuses):
        pointer = f"/statuses/{index}"
        if spec.category not in CATEGORIES:
            raise _invalid(f"{pointer}/category")
        known = stored.get(spec.id)
        if known is not None and known[1] != spec.category:
            raise _invalid(f"{pointer}/category")
        if spec.default != (known[2] if known is not None else created and spec.default):
            raise _invalid(f"{pointer}/category_default")
        was_live = known is not None and known[3] is None
        if spec.archived and (spec.default or known is None):
            # a default status is never archived, and a status is not created archived
            raise _invalid(f"{pointer}/archived")
        if spec.move_to is None:
            if spec.archived and was_live:
                going[spec.id] = None
            continue
        target = by_id.get(spec.move_to)
        named = None if target is None or target.default else target.id
        resent = target is not None and target.category == spec.category and named == moves.get(spec.id)
        if spec.archived and known is not None and not was_live and resent:
            # the stored successor of a status that stays archived, sent back as it was read
            continue
        if not (spec.archived and was_live) or target is None or target.archived or target.category != spec.category:
            raise _invalid(f"{pointer}/move_to")
        going[spec.id] = named
    if created:
        defaults = sorted(spec.category for spec in statuses if spec.default)
        if defaults != sorted(CATEGORIES):
            raise _invalid("/statuses")
    return going


def _check_transitions(
    transitions: Sequence[TransitionSpec],
    stored: Mapping[UUID, tuple[Any, ...]],
    statuses: Mapping[UUID, StatusSpec],
    going: Mapping[UUID, UUID | None],
) -> dict[UUID, bool]:
    """The form of the transitions of a request against the stored ones (`400 request_invalid` with the pointer);
    whether each is archived once the request is applied: a live transition from or to a status that goes is
    archived with it. Two live transitions of one pair are `409 conflict` with `detail.reason` `exists`."""
    _check_ids([spec.id for spec in transitions], "/transitions")
    if not set(stored) <= {spec.id for spec in transitions}:
        raise _invalid("/transitions")
    known_codes = conditions.registered()
    archived: dict[UUID, bool] = {}
    pairs: set[tuple[UUID | None, UUID]] = set()
    for index, spec in enumerate(transitions):
        pointer = f"/transitions/{index}"
        ends = (spec.source, spec.target)
        if spec.target not in statuses or spec.source == spec.target:
            raise _invalid(f"{pointer}/to_status_id")
        if spec.source is not None and spec.source not in statuses:
            raise _invalid(f"{pointer}/from_status_id")
        known = stored.get(spec.id)
        if known is not None and (known[1], known[2]) != ends:
            raise _invalid(f"{pointer}/from_status_id", f"{pointer}/to_status_id")
        codes = spec.conditions
        if len(set(codes)) != len(codes) or not set(codes) <= set(known_codes):
            raise _invalid(f"{pointer}/conditions")
        gone = [end for end in ends if end is not None and statuses[end].archived]
        was_live = known is not None and known[4] is None
        if not spec.archived and gone and not (was_live and set(gone) <= set(going)):
            # only a live transition follows a status that goes now; nothing else leads to an archived status
            raise _invalid(f"{pointer}/archived")
        if spec.archived and known is None:
            raise _invalid(f"{pointer}/archived")
        archived[spec.id] = spec.archived or bool(gone)
        if not archived[spec.id]:
            if ends in pairs:
                raise HubError("conflict", detail={"reason": "exists"})
            pairs.add(ends)
    return archived


def final_status(connection: Connection, org: UUID, topic: UUID | None, status: UUID | None) -> UUID | None:
    """The status a task of `topic` of the organization `org` that holds `status` stands in, by the stored
    configuration alone (the invariant of ADR-906 section 1, "A status that goes"): a live status of the topic's
    workflow is itself; an archived one is its `move_to`; a status of another workflow - the topic was given another
    one - is what the topic's `mapping` names for it; anything else, and null, is the default status of the task's
    category (null). The writes of the configuration keep every `move_to` and every value of a `mapping` a live status
    of its workflow or null (`put_workflow`, `put_topic_workflow`), so one step answers: no chain is followed, whatever
    order requests and steps of the job take. Every move of a task the hub makes moves it to this status. Null - and a
    status that is no row, which the foreign key of the task's row excludes - finds no row: the default status. A
    topic ref is unique only within its organization, so the topic's row is read by both."""
    found = connection.execute(
        "SELECT s.workflow_id, s.archived_at, s.move_to, w.workflow_id, w.mapping FROM hub.workflow_status s"
        " LEFT JOIN hub.topic_workflow w ON w.org_id = %s AND w.topic_id = %s WHERE s.id = %s",
        (org, topic, status),
    ).fetchone()
    if found is None:
        return None
    workflow, archived_at, move_to, used, mapping = found
    if workflow == used:
        return status if archived_at is None else cast(UUID | None, move_to)
    wanted = (mapping or {}).get(str(status))
    return None if wanted is None else UUID(wanted)


def final_statuses(connection: Connection, org: UUID, topic: UUID, statuses: Sequence[UUID]) -> dict[UUID, UUID | None]:
    """`final_status` of each of `statuses` for `topic` of `org`, in one statement: the same answer per status. The
    topic's `mapping` comes with the first row alone: it names every status of the topic's changes so far, and with
    each row the answer grew with the square of them (over 100 ms after 15 to 20 changes, inventory V-PR2190-b)."""
    if not statuses:
        return {}
    found = connection.execute(
        "SELECT s.id, s.workflow_id, s.archived_at, s.move_to, w.workflow_id,"
        " CASE WHEN row_number() OVER () = 1 THEN w.mapping END FROM hub.workflow_status s"
        " LEFT JOIN hub.topic_workflow w ON w.org_id = %s AND w.topic_id = %s WHERE s.id = ANY(%s::uuid[])",
        (org, topic, sorted(set(statuses))),
    ).fetchall()
    # the topic has one row at most, so the mapping of the row that carries it is that of all
    mapping: dict[str, str | None] = next((row[5] for row in found if row[5] is not None), {})
    answer: dict[UUID, UUID | None] = dict.fromkeys(statuses)
    for status, workflow, archived_at, move_to, used, _mapping in found:
        if workflow == used:
            answer[status] = status if archived_at is None else cast(UUID | None, move_to)
        else:
            wanted = mapping.get(str(status))
            answer[status] = None if wanted is None else UUID(wanted)
    return answer


def put_workflow(
    connection: Connection,
    user: UUID,
    org: UUID,
    workflow: UUID,
    *,
    expected_version: int,
    statuses: Sequence[StatusSpec],
    transitions: Sequence[TransitionSpec],
    now: datetime,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/workflows/{workflow}` in the caller's transaction (module docstring)."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if not is_uuid7(str(workflow)):
        raise HubError("not_found")
    _lock_org(connection, org)
    # this request records the moves of the statuses it archives (`topic_moves.record_archive`): the trigger
    # `workflow_status_archive_noted` notes no archive of it (migration `20261223205700_topic_move`)
    connection.execute("SELECT pg_catalog.set_config('agent_hub.moves_recorded', 'on', true)")
    held = _lock_workflow(connection, workflow)
    if held is not None and held[0] != org:
        raise HubError("id_conflict")
    version = 0 if held is None else held[1]
    if expected_version != version:
        raise HubError("version_conflict", detail={"expected": version})
    if held is not None and held[2] is not None:
        # an archived workflow is restored first
        raise HubError("conflict", detail={"reason": "archived"})
    created = held is None
    stored_statuses = {row[0]: row for row in _statuses(connection, workflow, " FOR UPDATE")}
    stored_transitions = {row[0]: row for row in _transitions(connection, workflow, " FOR UPDATE")}
    moves: dict[UUID, UUID | None] = dict(
        connection.execute(
            "SELECT id, move_to FROM hub.workflow_status WHERE workflow_id = %s AND archived_at IS NOT NULL",
            (workflow,),
        ).fetchall()
    )
    going = _check_statuses(statuses, stored_statuses, created=created, moves=moves)
    by_id = {spec.id: spec for spec in statuses}
    back = [spec.id for spec in statuses if not spec.archived and spec.id in moves]
    if back and _waiting(connection, org, workflow, back):
        # tasks of a status taken back still wait for their move: back now, they would stay where a move in one go
        # had taken them away from; the request is refused until the job has moved them
        raise HubError("conflict", detail={"reason": "moving"})
    archived = _check_transitions(transitions, stored_transitions, by_id, going)
    new_statuses = [spec.id for spec in statuses if spec.id not in stored_statuses]
    new_transitions = [spec.id for spec in transitions if spec.id not in stored_transitions]
    if _foreign(connection, "workflow_status", workflow, new_statuses) or _foreign(
        connection, "workflow_transition", workflow, new_transitions
    ):
        raise HubError("id_conflict")
    live_statuses = sum(1 for spec in statuses if not spec.archived)
    if live_statuses > LIVE_STATUSES:
        raise _quota("workflow", LIVE_STATUSES, live_statuses, "/statuses")
    live_transitions = sum(1 for gone in archived.values() if not gone)
    if live_transitions > LIVE_TRANSITIONS:
        raise _quota("workflow", LIVE_TRANSITIONS, live_transitions, "/transitions")
    if created:
        _check_room(connection, "workflow", org, LIVE_WORKFLOWS, STORED_WORKFLOWS)
        connection.execute(
            "INSERT INTO hub.workflow (id, org_id, version, created_by, created_at) VALUES (%s, %s, 1, %s, %s)",
            (workflow, org, user, now),
        )
    else:
        connection.execute("UPDATE hub.workflow SET version = version + 1 WHERE id = %s", (workflow,))
    _write_statuses(connection, (workflow, org), statuses, stored_statuses, now)
    _write_transitions(connection, (workflow, org), transitions, stored_transitions, archived, now=now)
    # an archive taken back forgets who takes over; a status that goes stores it, and the job moves its tasks there
    connection.execute(
        "UPDATE hub.workflow_status SET move_to = NULL, archived_by = NULL WHERE workflow_id = %s"
        " AND archived_at IS NULL AND archived_by IS NOT NULL",
        (workflow,),
    )
    _repoint(connection, workflow, going)
    # a board that shows a status that goes is changed in the same transaction (ADR-906 section 3, WM-05)
    boards.statuses_gone(connection, org, going, user=user, now=now)
    for status, target in going.items():
        connection.execute(
            "UPDATE hub.workflow_status SET move_to = %s, archived_by = %s WHERE id = %s", (target, user, status)
        )
    # the job moves the tasks (`agent_hub.workflows.moves`): only those of the topics that use this workflow - a task
    # of a topic given another workflow goes where that topic's mapping says (`final_status`), which the archive does
    # not change, and that topic's move names its status already
    topic_moves.record_archive(connection, org, workflow, list(going), user=user, now=now)
    _audit(
        connection,
        user,
        "workflow.put",
        ("workflow", workflow),
        org=org,
        now=now,
        version=version + 1,
        statuses=live_statuses,
        transitions=live_transitions,
        created=created,
    )
    return {"workflow": workflow_json(connection, org, workflow)}


def _waiting(connection: Connection, org: UUID, workflow: UUID, statuses: Sequence[UUID]) -> bool:
    """Whether a task of a topic that uses `workflow` still holds one of the archived `statuses` (its move waits for
    the job), and else take them out of the moves of those topics (they are live again, `topic_moves.forget_live`).
    Only the topics whose move runs or failed and names one are probed, each status above the move's cursor and the
    tasks a step passed over below it: never the index entries a finished move left behind, and never the tasks of a
    status in every topic. An archive no move names - the previous hub code's, which records no move, noted by the
    trigger `workflow_status_archive_noted` in `archive_noted_at` - counts as waiting until a round of the
    reconciliation that began after it went over every topic (`hub.topic_move_scan.settled_at`): that round records the
    move of every task that still holds the status (`topic_moves.reconcile`), which the probe above then finds; a status
    so seen whose tasks all moved is taken back like any other."""
    named = list(statuses)
    unseen = connection.execute(
        "SELECT 1 FROM hub.workflow_status s WHERE s.id = ANY(%s::uuid[]) AND s.archive_noted_at IS NOT NULL"
        " AND NOT coalesce((SELECT c.settled_at > s.archive_noted_at FROM hub.topic_move_scan c WHERE c.id = 1), false)"
        " LIMIT 1",
        (named,),
    ).fetchone()
    if unseen is not None:
        return True
    found = connection.execute(
        "SELECT 1 FROM hub.topic_workflow w JOIN hub.topic_move m ON m.topic_id = w.topic_id AND m.state <> 'done'"
        " AND m.org_id = %s AND m.statuses && %s::uuid[] CROSS JOIN LATERAL unnest(m.statuses) c"
        " WHERE w.workflow_id = %s AND c = ANY(%s::uuid[]) AND (EXISTS (SELECT 1 FROM hub.task t"
        " WHERE t.topic_id = w.topic_id AND t.status_id = c AND t.org_id = m.org_id"
        " AND t.id > coalesce(CASE WHEN m.cursor_status = c THEN m.cursor END, %s::uuid))"
        " OR EXISTS (SELECT 1 FROM hub.task t WHERE m.cursor_status = c AND t.id = ANY(m.skipped)"
        " AND t.topic_id = w.topic_id AND t.status_id = c AND t.org_id = m.org_id)) LIMIT 1",
        (org, named, workflow, named, topic_moves.FIRST_ID),
    ).fetchone()
    if found is not None:
        return True
    topic_moves.forget_live(connection, org, named, workflow=workflow)
    return False


def _repoint(connection: Connection, workflow: UUID, going: Mapping[UUID, UUID | None]) -> None:
    """Keep every stored successor a live status or null (the invariant of `final_status`) when statuses go: an
    archived status of the workflow whose successor goes now, and every value of the mapping of a topic that uses the
    workflow that names a status that goes, take that status's successor - where a move in one go had taken their
    tasks. The successors of a request are live statuses (`_check_statuses`), so one step keeps the invariant."""
    for status, target in going.items():
        connection.execute(
            "UPDATE hub.workflow_status SET move_to = %s WHERE workflow_id = %s AND archived_at IS NOT NULL"
            " AND move_to = %s",
            (target, workflow, status),
        )
    if not going:
        return
    names = {str(status): None if target is None else str(target) for status, target in going.items()}
    found = connection.execute(
        "SELECT org_id, topic_id, mapping FROM hub.topic_workflow WHERE workflow_id = %s"
        " AND EXISTS (SELECT 1 FROM jsonb_each_text(mapping) e WHERE e.value = ANY(%s)) FOR UPDATE",
        (workflow, list(names)),
    ).fetchall()
    for org, topic, mapping in found:
        renamed = {key: names.get(value, value) if value is not None else None for key, value in mapping.items()}
        connection.execute(
            "UPDATE hub.topic_workflow SET mapping = %s WHERE org_id = %s AND topic_id = %s",
            (Jsonb(renamed), org, topic),
        )


def _archived_at(archived: bool, stored: datetime | None, now: datetime) -> datetime | None:
    """The time an object was archived: none for a live one, the stored time of one that stays archived, else now."""
    if not archived:
        return None
    return now if stored is None else stored


def _write_statuses(
    connection: Connection,
    place: tuple[UUID, UUID],
    statuses: Sequence[StatusSpec],
    stored: Mapping[UUID, tuple[Any, ...]],
    now: datetime,
) -> None:
    """Store the checked statuses of the workflow `place` (workflow, organization) in their order; a row whose
    position and archive are the stored ones is left alone, so no history row is written for it."""
    workflow, org = place
    for position, spec in enumerate(statuses):
        known = stored.get(spec.id)
        if known is None:
            connection.execute(
                "INSERT INTO hub.workflow_status (id, workflow_id, org_id, category, position, category_default)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (spec.id, workflow, org, spec.category, position, spec.default),
            )
            continue
        archived_at = _archived_at(spec.archived, known[3], now)
        connection.execute(
            "UPDATE hub.workflow_status SET position = %s, archived_at = %s WHERE id = %s"
            " AND (position, archived_at) IS DISTINCT FROM (%s, %s)",
            (position, archived_at, spec.id, position, archived_at),
        )


def _write_transitions(
    connection: Connection,
    place: tuple[UUID, UUID],
    transitions: Sequence[TransitionSpec],
    stored: Mapping[UUID, tuple[Any, ...]],
    archived: Mapping[UUID, bool],
    *,
    now: datetime,
) -> None:
    """Store the checked transitions of the workflow `place` in their order, each archived as `archived` says (a
    live transition from or to a status that goes is archived with it); an unchanged row is left alone."""
    workflow, org = place
    for position, spec in enumerate(transitions):
        known = stored.get(spec.id)
        codes = Jsonb(list(spec.conditions))
        if known is None:
            connection.execute(
                "INSERT INTO hub.workflow_transition (id, workflow_id, org_id, from_status_id, to_status_id,"
                " conditions, position) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (spec.id, workflow, org, spec.source, spec.target, codes, position),
            )
            continue
        archived_at = _archived_at(archived[spec.id], known[4], now)
        connection.execute(
            "UPDATE hub.workflow_transition SET conditions = %s, position = %s, archived_at = %s WHERE id = %s"
            " AND (conditions, position, archived_at) IS DISTINCT FROM (%s, %s, %s)",
            (codes, position, archived_at, spec.id, codes, position, archived_at),
        )


def _check_room(connection: Connection, table: str, org: UUID, live_max: int, stored_max: int) -> None:
    """The organization holds fewer than its bounds of `table` rows, live and stored (`413 quota_exceeded`, scope
    `org`); the caller holds the organization's configuration lock. `table` is a constant of this module."""
    live, stored = cast(
        tuple[int, int],
        connection.execute(
            f"SELECT count(*) FILTER (WHERE archived_at IS NULL), count(*) FROM hub.{table} WHERE org_id = %s", (org,)
        ).fetchone(),
    )
    if live >= live_max:
        raise _quota("org", live_max, live)
    if stored >= stored_max:
        raise _quota("org", stored_max, stored)


def archive_workflow(
    connection: Connection, user: UUID, org: UUID, workflow: UUID, *, archived: bool, now: datetime
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/workflows/{workflow}/archive` and `…/unarchive`: a workflow a topic still uses is not
    archived (`409 conflict` with `detail.reason` `in_use`: the topic is given another workflow first); taking the
    archive back needs room among the live workflows. A repetition changes nothing."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    _lock_org(connection, org)
    held = _lock_workflow(connection, workflow)
    if held is None or held[0] != org:
        raise HubError("not_found")
    if (held[2] is not None) == archived:
        unchanged()
        return {"workflow": workflow_json(connection, org, workflow)}
    if archived:
        used = connection.execute(
            "SELECT 1 FROM hub.topic_workflow WHERE org_id = %s AND workflow_id = %s LIMIT 1", (org, workflow)
        ).fetchone()
        if used is not None:
            raise HubError("conflict", detail={"reason": "in_use"})
    else:
        live = _count(connection, "SELECT count(*) FROM hub.workflow WHERE org_id = %s AND archived_at IS NULL", (org,))
        if live >= LIVE_WORKFLOWS:
            raise _quota("org", LIVE_WORKFLOWS, live)
    connection.execute(
        "UPDATE hub.workflow SET version = version + 1, archived_at = %s, archived_by = %s WHERE id = %s",
        (now if archived else None, user if archived else None, workflow),
    )
    action = "workflow.archive" if archived else "workflow.unarchive"
    _audit(connection, user, action, ("workflow", workflow), org=org, now=now, version=held[1] + 1)
    return {"workflow": workflow_json(connection, org, workflow)}


# --- the resolutions of the organization ---

_RESOLUTION = "id, position, created_by, created_at, archived_at"


def _resolution_json(row: tuple[Any, ...]) -> dict[str, Any]:
    resolution_id, position, created_by, created_at, archived_at = row
    return {
        "resolution_id": str(resolution_id),
        "position": position,
        "created_by": str(created_by),
        "created_at": format_time(created_at),
        "archived_at": _time(archived_at),
    }


def list_resolutions(
    connection: Connection,
    user: UUID,
    org: UUID,
    *,
    archived: bool,
    after: UUID | None = None,
    limit: int = STORED_RESOLUTIONS,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/resolutions`: the live resolutions of the organization, with `archived` the archived ones
    as well, by position, then ID. The built-in resolution has no row. Without `limit` the stored bound
    keeps the answer whole; with it, or `after` (the resolutions after this one of the list, `400 request_invalid` at
    `/after` when the list does not hold it), a page. `total` is the number of the list, whatever the page."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    live = "" if archived else " AND archived_at IS NULL"
    found = connection.execute(
        f"SELECT {_RESOLUTION} FROM hub.resolution WHERE org_id = %s{live} ORDER BY position, id LIMIT %s",
        (org, STORED_RESOLUTIONS),
    ).fetchall()
    start = 0
    if after is not None:
        start = next((index for index, row in enumerate(found, 1) if row[0] == after), 0)
        if start == 0:
            raise _invalid("/after")
    page = found[start : start + limit]
    return {"resolutions": [_resolution_json(row) for row in page], "total": len(found)}


def _lock_resolution(connection: Connection, resolution: UUID) -> tuple[Any, ...] | None:
    found: tuple[Any, ...] | None = connection.execute(
        f"SELECT org_id, {_RESOLUTION} FROM hub.resolution WHERE id = %s FOR UPDATE", (resolution,)
    ).fetchone()
    return found


def put_resolution(
    connection: Connection, user: UUID, org: UUID, resolution: UUID, *, position: int, now: datetime
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/resolutions/{resolution}` `{position}`: a new resolution under the client-chosen UUIDv7,
    or the new position of a stored one. Repeating the stored position changes nothing."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if not is_uuid7(str(resolution)):
        raise HubError("not_found")
    _lock_org(connection, org)
    held = _lock_resolution(connection, resolution)
    if held is not None and held[0] != org:
        raise HubError("id_conflict")
    if held is not None and held[2] == position:
        unchanged()
        return {"resolution": _resolution_json(held[1:])}
    if held is None:
        _check_room(connection, "resolution", org, LIVE_RESOLUTIONS, STORED_RESOLUTIONS)
        connection.execute(
            "INSERT INTO hub.resolution (id, org_id, position, created_by, created_at) VALUES (%s, %s, %s, %s, %s)",
            (resolution, org, position, user, now),
        )
    else:
        connection.execute("UPDATE hub.resolution SET position = %s WHERE id = %s", (position, resolution))
    _audit(
        connection,
        user,
        "resolution.put",
        ("resolution", resolution),
        org=org,
        now=now,
        position=position,
        created=held is None,
    )
    return {"resolution": _resolution_json(cast(tuple[Any, ...], _lock_resolution(connection, resolution))[1:])}


def archive_resolution(
    connection: Connection, user: UUID, org: UUID, resolution: UUID, *, archived: bool, now: datetime
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/resolutions/{resolution}/archive` and `…/unarchive`. An archived resolution stays on the
    tasks that hold it and is offered no more: archiving changes no task. A repetition changes nothing."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    _lock_org(connection, org)
    held = _lock_resolution(connection, resolution)
    if held is None or held[0] != org:
        raise HubError("not_found")
    if (held[5] is not None) == archived:
        unchanged()
        return {"resolution": _resolution_json(held[1:])}
    if not archived:
        live = _count(
            connection, "SELECT count(*) FROM hub.resolution WHERE org_id = %s AND archived_at IS NULL", (org,)
        )
        if live >= LIVE_RESOLUTIONS:
            raise _quota("org", LIVE_RESOLUTIONS, live)
    connection.execute(
        "UPDATE hub.resolution SET archived_at = %s WHERE id = %s", (now if archived else None, resolution)
    )
    _audit(
        connection,
        user,
        "resolution.archive" if archived else "resolution.unarchive",
        ("resolution", resolution),
        org=org,
        now=now,
    )
    return {"resolution": _resolution_json(cast(tuple[Any, ...], _lock_resolution(connection, resolution))[1:])}


# --- what the hub holds about a topic ---


def topic_workflow(connection: Connection, org: UUID, topic: UUID | None, lock: str = "") -> UUID | None:
    """The own workflow the topic of the organization `org` uses; None: the built-in default workflow (no topic, no
    row, or a row without one). A topic ref is unique only within its organization (ADR-906 section 1, "A topic's
    identity"): another organization's topic with the same ref is another topic. `lock` holds the topic's row
    (` FOR SHARE`)."""
    if topic is None:
        return None
    found = connection.execute(
        f"SELECT workflow_id FROM hub.topic_workflow WHERE org_id = %s AND topic_id = %s{lock}", (org, topic)
    ).fetchone()
    return None if found is None else cast(UUID | None, found[0])


def _topic_json(topic: UUID, workflow: UUID | None) -> dict[str, Any]:
    return {"topic_id": str(topic), "workflow_id": None if workflow is None else str(workflow)}


def get_topic(connection: Connection, user: UUID, org: UUID, topic: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/topics/{topic}/work`: what the hub holds about a topic of the organization - the workflow
    it uses, null for the built-in default workflow, whether its keys were started (`keys`, null before; ADR-906
    section 2), and the state of the move of its tasks a change of its workflow or an archive left to the job
    (`move_state`: `running`, `done` or `failed`, null when it never had one, and null for a caller who is no admin of
    the organization - a move exists only when a task was left to move, invariant 2;
    `agent_hub.workflows.moves.visible_state`) (`404 not_found` for an unknown topic)."""
    from agent_hub.workitems.store import topic_keys  # noqa: PLC0415 - the issue types area imports the tasks area

    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    if not topic_known(connection, org, topic):
        raise HubError("not_found")
    return {
        "topic": {
            **_topic_json(topic, topic_workflow(connection, org, topic)),
            "keys": topic_keys(connection, org, topic),
            "move_state": topic_moves.visible_state(connection, user, org, topic),
        }
    }


def _next_topic(below: str) -> str:
    """The newest topic of the organization below `below` (an SQL text; empty: the newest one): the topic IDs its
    `topic.profile` events name (`agent_hub.tasks.fields.topic_known`), one probe of the index `event_topics`. The hub
    accepts only a UUIDv7 there; the pattern keeps the cast to an ID safe whatever a stored row holds. A topic ID in
    its text form sorts like the ID."""
    return (
        "SELECT e.ref FROM hub.event e WHERE e.scope_id = %(org)s AND e.kind = 'topic.profile'"
        " AND e.ref ~ '^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'"
        f"{below and f' AND e.ref < {below}'} ORDER BY e.ref DESC LIMIT 1"
    )


def _topics_below(name: str, below: str) -> str:
    """The recursive query `name` of the topics below `below`, newest first and null after the last one. It steps from
    topic to topic, so a topic costs one probe however often it was renamed, and it goes only as far as it is read."""
    return (
        f"{name}(ref) AS (({_next_topic(below)}) UNION ALL"
        f" SELECT ({_next_topic(f'{name}.ref')}) FROM {name} WHERE {name}.ref IS NOT NULL)"
    )


def _every_topic(connection: Connection, org: UUID, *, before: UUID | None, limit: int) -> dict[str, Any]:
    """`list_topics` over every topic of the organization, whatever its workflow."""
    values = {"org": org, "before": None if before is None else str(before), "limit": limit}
    # one statement, so the total and the page are of one moment; the total stands in every row, also in the only one
    # of an empty page
    found = connection.execute(
        f"WITH RECURSIVE {_topics_below('counted', '')},"
        f" {_topics_below('page', '' if before is None else '%(before)s')}"
        " SELECT n.total, l.ref, w.workflow_id FROM (SELECT count(*) AS total FROM"
        f" (SELECT 1 FROM counted WHERE ref IS NOT NULL LIMIT {TOPICS_TOTAL_MAX}) c) n"
        " LEFT JOIN (SELECT ref FROM page WHERE ref IS NOT NULL LIMIT %(limit)s) l ON true"
        " LEFT JOIN hub.topic_workflow w ON w.org_id = %(org)s AND w.topic_id = l.ref::uuid ORDER BY l.ref DESC",
        values,
    ).fetchall()
    return {
        "topics": [_topic_json(UUID(ref), used) for _total, ref, used in found if ref is not None],
        "total": int(found[0][0]),
    }


def list_topics(
    connection: Connection,
    user: UUID,
    org: UUID,
    *,
    workflow: UUID | None,
    before: UUID | None,
    limit: int,
    every: bool = False,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/topics/work`: the topics of the organization that use an own workflow, newest first (by
    topic ID), `limit` after the topic `before`; with `workflow` only those that use that workflow. `total` is the
    hub's number of the topics the filter selects, whatever the page. A topic the list does not name uses the
    built-in default workflow. With `every` (`all=true`, not beside `workflow`) the list holds every topic of the
    organization, those with the built-in default workflow as well, and `total` is counted up to `TOPICS_TOTAL_MAX`
    (that figure means "that many or more")."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    if every:
        return _every_topic(connection, org, before=before, limit=limit)
    where, params = "org_id = %s AND workflow_id IS NOT NULL", [org]
    if workflow is not None:
        where, params = "org_id = %s AND workflow_id = %s", [org, workflow]
    total = _count(connection, f"SELECT count(*) FROM hub.topic_workflow WHERE {where}", params)
    page = "" if before is None else " AND topic_id < %s"
    found = connection.execute(
        f"SELECT topic_id, workflow_id FROM hub.topic_workflow WHERE {where}{page} ORDER BY topic_id DESC LIMIT %s",
        (*params, *(() if before is None else (before,)), limit),
    ).fetchall()
    return {"topics": [_topic_json(topic, used) for topic, used in found], "total": total}


def live_statuses(connection: Connection, workflow: UUID | None) -> dict[UUID, tuple[str, bool]]:
    """Status ID -> (category, default) of the live statuses of a workflow (none for the built-in one)."""
    if workflow is None:
        return {}
    return {
        status: (category, default)
        for status, category, default, archived_at in _statuses(connection, workflow)
        if archived_at is None
    }


def _take_back(connection: Connection, org: UUID, topic: UUID, workflow: UUID, waiting: Sequence[UUID]) -> list[UUID]:
    """The statuses of the topic's move (`waiting`) that belong to `workflow`, which the topic goes back to: they are
    live for the topic again and leave its move, with a cursor on one of them. `409 conflict` `moving` while a task of
    the topic still holds one: under the workflow its status would read as its own again, where a move in one go had
    taken it away; refused until the job moved it."""
    statuses_of_new = {row[0] for row in _statuses(connection, workflow)}
    back = sorted(set(waiting) & statuses_of_new)
    if topic_moves.held_of(connection, org, topic, back):
        raise HubError("conflict", detail={"reason": "moving"})
    topic_moves.forget_live(connection, org, back, topics=[topic])
    return back


def put_topic_workflow(
    connection: Connection,
    user: UUID,
    org: UUID,
    topic: UUID,
    *,
    workflow: UUID | None,
    mapping: Mapping[UUID, UUID],
    now: datetime,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/topics/{topic}/workflow` `{workflow_id, mapping}` in the caller's transaction (module
    docstring): `400 request_invalid` at `/workflow_id` for a workflow that is not a live one of the organization and
    at `/mapping` for an entry that does not lead from a status of the old workflow to a live status of the same
    category of the new one. Naming the workflow the topic uses changes nothing."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if not topic_known(connection, org, topic):
        raise HubError("not_found")
    _lock_org(connection, org)
    before = topic_workflow(connection, org, topic, " FOR UPDATE")
    for held in sorted(found for found in {before, workflow} if found is not None):
        locked = _lock_workflow(connection, held)
        if held == workflow and (locked is None or locked[0] != org or locked[2] is not None):
            raise _invalid("/workflow_id")
    if before == workflow:
        unchanged()
        return {"topic": _topic_json(topic, workflow)}
    old_rows = [] if before is None else _statuses(connection, before)
    old = {status: category for status, category, _default, _archived in old_rows}
    new = live_statuses(connection, workflow)
    targets: dict[UUID, UUID | None] = {}
    for source, target in mapping.items():
        if source not in old or target not in new or new[target][0] != old[source]:
            raise _invalid("/mapping")
        targets[source] = None if new[target][1] else target
    # The statuses the topic's tasks hold that this change gives a successor, read under the topic's row and the rows
    # of both workflows: the live statuses of the old workflow a task holds, one probe each (`topic_moves.held_of`),
    # and the statuses of the topic's move while it runs or failed - an archived status of the old workflow and a
    # status of an earlier one. No skip scan over the topic's tasks: it steps over the dead entries a move leaves in
    # the index, which a request cannot bound (inventory V-PR2190-b). A status no move names - a write of the previous
    # hub code during the rollout - is the reconciliation's (module docstring of `agent_hub.workflows.moves`, "Statuses
    # no move names"); the stored mapping below keeps its successor.
    waiting = topic_moves.waiting(connection, org, topic)
    back = [] if workflow is None else _take_back(connection, org, topic, workflow, waiting)
    live_old = [status for status, _category, _default, archived in old_rows if archived is None]
    holding = sorted({*topic_moves.held_of(connection, org, topic, live_old), *(set(waiting) - set(back))})
    # The stored mapping is the request's, carried forward: where a move in one go had taken a task before this change
    # (its final status under the old configuration) is what the request maps - so a task that still waits for an
    # earlier change of the topic or for an archive of the old workflow ends where it had ended if every move had been
    # made at once (`final_status`). Besides the statuses the tasks hold, the archived statuses of the old workflow and
    # the statuses the old mapping names keep their successor where they have one: a task of the previous code's that
    # holds one, which no move names yet, ends there once the reconciliation recorded its move.
    stored = connection.execute(
        "SELECT mapping FROM hub.topic_workflow WHERE org_id = %s AND topic_id = %s", (org, topic)
    ).fetchone()
    named = {UUID(source) for source in ((stored[0] if stored else None) or {})}
    archived_old = {status for status, _category, _default, archived in old_rows if archived is not None}
    moved_by = {*targets, *holding}
    finals = final_statuses(connection, org, topic, sorted(moved_by | named | archived_old))
    stored_map: dict[UUID, UUID | None] = {}
    for status in sorted(finals):
        before_move = finals[status]
        mapped = None if before_move is None else targets.get(before_move)
        if status in moved_by or mapped is not None:
            stored_map[status] = mapped
    # the row of the topic of this organization: another organization's topic with the same ref has its own row
    # (`(org_id, topic_id)`, ADR-906 section 1, "A topic's identity"), which this neither reads nor refuses on
    connection.execute(
        "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, mapping, updated_by, updated_at)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (org_id, topic_id) DO UPDATE"
        " SET workflow_id = EXCLUDED.workflow_id, mapping = EXCLUDED.mapping, updated_by = EXCLUDED.updated_by,"
        " updated_at = EXCLUDED.updated_at",
        (
            topic,
            org,
            workflow,
            Jsonb({str(source): None if target is None else str(target) for source, target in stored_map.items()}),
            user,
            now,
        ),
    )
    # the boards of the topic show the statuses of the new workflow from now on (ADR-906 section 3, WM-05)
    boards.workflow_changed(connection, org, topic, workflow, stored_map, user=user, now=now)
    # the job moves the tasks by the stored mapping (`agent_hub.workflows.moves`); the request moves none
    topic_moves.record(connection, org, topic, holding, user=user, now=now)
    _audit(
        connection,
        user,
        "topic.workflow",
        ("topic", topic),
        org=org,
        now=now,
        workflow_id=None if workflow is None else str(workflow),
        from_workflow_id=None if before is None else str(before),
    )
    return {"topic": _topic_json(topic, workflow)}
