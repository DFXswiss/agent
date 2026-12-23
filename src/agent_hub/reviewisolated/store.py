"""The isolated review task of Review 2 (ADR-1882 as amended on 2026-12-23).

The hub decides the Review 2 model per base (`agent_hub.automerge.rules.policy.decide`): once a base's preferred model
is in effect, a Review 2 of another model is refused at the merge. Whether a task may start that reviewer itself is
decided per task (`agent_hub.agents.review_child.decide`, check H4b of `agent_hub.operations.register`): never for a
task that read production logs (ADR-775 section 3: its sessions stay with Anthropic), never without a record of the
family, and only on a device that runs the program. A task whose organization holds the record starts the reviewer
directly as its child on that record; this module covers the two cases where it cannot: the task read production logs,
or no device takes the child. Before this amendment such a task could produce no Review 2 the merge accepts at all. Now
the hub runs that Review 2 for it in an isolated review task:

**Order** (`order`, in the registration's transaction). When the hub refuses a task's review subagent of a base's
preferred model because the task read production logs (`LOGS`), or accepts it but finds no device for it
(`NO_DEVICE`), it orders one isolated
review for every open pull request of a core repository linked to the task in a working role or by its title whose base
decides exactly that model now (`agent_hub.openpulls.store.decided_preferred`) and whose head has no counted Review 2
of the model (`posted`): a row of `hub.review_isolated` with the pull request's repository, number, head and base, the
model, its program and the reason, once per pull request, head and model (`review_isolated_head`). The hub takes these
facts from its own rows of the pull requests (`hub.core_pull`, read in the clear, ADR-1137); nothing of the
registration's sealed parameters - the subagent's prompt - is read or kept, and nothing of the parent task's context.
The refusal of the registration itself stays as it is: the parent session never gets a session of another provider.

**Access** (`access_of`): only the organization's primary subscription record of the family (`access.org_record`,
`ORG`; the organization holds the second program's subscription like its first-program subscriptions, ADR-1882
amendments of 2026-12-21 and 2026-12-23). No person's own record serves the isolated task. Without the organization's
record the row is `refused` with `CREDENTIAL_MISSING`, and the parent is told the next step.

**Placement** (`start`): any device the scheduler offers for the workgroup that runs the program (`load.decide` with the
isolated task's pin, `load.runtime_of`), never bound to the parent's device. None: `refused` with `NO_DEVICE`. A refused
row is decided again by every later pass: a record or a device that comes later starts it then.

**The isolated task** (`_capture`, `start`): a task of the parent's workgroup and owner - so its GitHub operations act
with the same identity as the parent's and the merge rule counts its Review 2 exactly as it would count the parent's
(it binds to the head and the model, never to the task) -, untitled (the hub seals nothing), handled as a session,
pinned to the program, its family and the access kind (`hub.task_combination`) with the model as its chosen model, and
one main session placed by the scheduler (first transition reason `REASON`). The task never read production logs (it
is new), and its sessions register only `SCOPE` (`out_of_scope`, check H2 of the registration): the review reads of
`review_child.SCOPE`, one reviewer subagent of exactly the model from the main session, without a profile of its own,
`github.comment` only as the A38 Review 2 of exactly the head with the model (which is never posted, "Hand-over"),
and `task.complete`. No production data, mailbox, chat, vault, web request, laptop or any other subagent. The task's
profile `PROFILE` (`task.agent_profile`) also limits the reads of every session of it, the reviewer included, to the
own task (read reach `task`): the runner refuses `get_task_messages`, `get_task`, `list_tasks` and the whiteboards of
any other task or of the workgroup, and the hub refuses such a session every device read of another task
(`read_refused`, `GET /v1/device/tasks/{task}` and `GET /v1/device/workgroups/{wg}/tasks` with the reading session
named), so neither the parent's chat nor any other content of it reaches the isolated task (ADR-775 section 3).

**Prompt** (`review_text`, listed by `agent_hub.notices.pull` once the session's start ended its turn): the hub writes
every word from the row's fields - the repository, number, head, base and model - and the fixed review prompt of run 2
(`agent_hub.coordinator.texts.run_prompt`). The session starts the reviewer, hands its A38 record over and answers with
the record unchanged, and books the task as done.

**Hand-over** (`hand_over`, `comment_refusal`). The A38 guard counts only review comments of the pull request's author,
and the platform refuses a review comment of another account (as on a pull request a person opened from a fork with an
own account), so the isolated task never posts on GitHub, and the guard's author rule is not touched. The isolated
session registers `github.comment` with `"a38_review": true` as every review session does; its device's pre-check
verifies the record's lane models against the isolated task's own reviewer session (KONZEPT E-80) and names the
record's facts in plaintext (`review_once`: run, head, defects, `blocks_merge`, model, and `record_digest`, the
SHA-256 of the record's body). The hub refuses that registration (`params_invalid`, nothing is posted) and keeps the
facts (`handed_at`, `defects`, `blocks_merge`, `record_digest`; never the text, KONZEPT E-67) once it verified them
itself: an A38 Review 2 of exactly the row's head and model, and a subagent session of the isolated task
that ran with that model (`hub.session.model_id`). The parent's session is then told to post the record - the last
answer of the isolated task, which it reads with `get_task_messages` - unchanged under the pull request author's
identity. Its device's E-80 check accepts the record's model as attested for exactly that head (`handed_reviews` of
`GET /v1/device/tasks/{task}`, `agent_runner.github.a38_models`), and the hub accepts that registration only when its
facts equal the kept ones for that head, the digest included, so only exactly the reviewer's text is posted under the
handed model (`comment_refusal`). ADR-775 section 3 holds: the parent receives the review
record only, which holds no production data, and nothing of the parent reaches the isolated task.

**End** (`step`): `ended` with `POSTED` once the hub's reader stored a counted Review 2 of the model at the head
(`hub.core_review`, the author's, as the guard selects it), `HEAD_MOVED` or `PULL_CLOSED` when the pull request moved
on, `SESSION_ENDED` when the isolated task's newest main session ended without handing a record over. The parent's
session is told the isolated task's ID when the row is decided (started or refused), the hand-over, and its end
(`parent_text`, the same notice kind), so no person is needed; the texts name only the pull request, the isolated task,
the model and a reason code.

Every statement here reads by an index of the new tables or of the rows it names (ADR-1191).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, pinning, review_child
from agent_hub.agents.combinations import Combination
from agent_hub.attention import store as attention_store
from agent_hub.boards import ranks
from agent_hub.crypto.ids import uuid7
from agent_hub.handling.settings import SESSION
from agent_hub.profiles.model import REACH_TASK, Profile
from agent_hub.profiles.store import snapshot
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Placement
from agent_hub.sessions import rows
from agent_hub.sessions.derive import IDLE
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import create_main_session
from agent_hub.sessions.taskstate import HUB, TaskRow, audit
from agent_hub.tasks import fields

Connection = psycopg.Connection[Any]
LOGS, CREDENTIAL_MISSING, NO_DEVICE = "logs_read", "credential_missing", "no_device"
"""Why the parent task could not start the reviewer itself (`reason`: `LOGS` or `NO_DEVICE`), and why an isolated review
is refused for now (`refusal`: `CREDENTIAL_MISSING` or `NO_DEVICE`)."""
ORDERED, STARTED, REFUSED, ENDED = "ordered", "started", "refused", "ended"
HANDED = "handed"
"""The audit step of a verified hand-over of the isolated task's record (module docstring, "Hand-over")."""
ORG = "org"
POSTED, HEAD_MOVED, SESSION_ENDED, PULL_CLOSED = "posted", "head_moved", "session_ended", "pull_closed"
REASON = "platform_review_isolated"
"""The reason of the first transition of the isolated task's main session."""
AUDIT = "pr.review_isolated"
SCOPE = review_child.SCOPE | {"github.comment", "subagent.request", "task.complete"}
"""The operations a session of an isolated review task may register (module docstring); `github.comment` and
`subagent.request` only in the narrow form `out_of_scope` checks."""
PROFILE = Profile("review_isolated", frozenset(SCOPE), REACH_TASK)
"""The rights profile of the isolated task (`task.agent_profile`, a snapshot no person assigns): exactly `SCOPE`, and
read reach `task` (ADR-094 section 3), so every session of the task - its main session and its reviewer, which takes
the task's snapshot - reads only its own task: never the parent's chat, row, whiteboard or any other task of the
workgroup (ADR-775 section 3). The runner applies the reach from the device state (`ReadScope.outside_reach`), and the
hub refuses such a session every device read of another task (`read_refused`)."""
ENDED_SESSIONS = ("stopped", "failed")
READER_GRACE = timedelta(minutes=10)
"""How long after its session ended a started isolated task still waits for the reader to store its Review 2
(`_outcome`)."""


@dataclass(frozen=True)
class Row:
    """A row of `hub.review_isolated` with what a decision reads."""

    id: UUID
    org_id: UUID
    wg_id: UUID
    parent_task_id: UUID
    parent_session_id: UUID
    repo_id: UUID
    repo: str
    number: int
    head_sha: str
    base: str
    model: str
    program: str
    reason: str
    state: str
    refusal: str | None
    task_id: UUID | None
    handed: bool = False
    """The isolated task handed its verified A38 record over (module docstring, "Hand-over")."""


@dataclass(frozen=True)
class Access:
    """The access an isolated review runs on (`access_of`): the combination of the organization's record (`ORG`)."""

    combination: Combination
    kind: str = ORG


@dataclass(frozen=True)
class Path:
    """A path the platform starts (`path`): the access and the device the scheduler chose."""

    access: Access
    device: UUID


@dataclass(frozen=True)
class Refused:
    """No path for now (`path`): `CREDENTIAL_MISSING` or `NO_DEVICE`."""

    reason: str


# --- order ----------------------------------------------------------------------------------------------------------

_LINKED = (
    "SELECT DISTINCT p.repo_id, p.number, p.head_sha, p.base, r.full_name FROM hub.core_pull_task ct"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE ct.task_id = %s AND (ct.source = 'title' OR ct.role = ANY(%s)) AND p.state = 'open'"
    " AND r.unlisted_at IS NULL AND r.full_name IS NOT NULL"
)
"""The open pull requests of core repositories linked to the task in a working role or by its title (the index of
`hub.core_pull_task` on the task, then each pull request by its key)."""
_POSTED = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_review v JOIN hub.core_pull p ON p.repo_id = v.repo_id"
    " AND p.number = v.number WHERE v.repo_id = %s AND v.number = %s AND v.head_sha = %s AND v.run = 2"
    " AND v.result <> 'invalid' AND v.author = p.author AND v.model = %s)"
)
"""A counted Review 2 of the model at the head: a valid record of the pull request's author, as the guard selects the
second run (`agent_hub.openpulls.store._REVIEW2`), by the index of `hub.core_review` on repository, number and time."""


def posted(connection: Connection, repo_id: UUID, number: int, head: str, model: str) -> bool:
    """Whether the head has a counted Review 2 of `model` (`_POSTED`)."""
    row = connection.execute(_POSTED, (repo_id, number, head, model)).fetchone()
    return bool(row is not None and row[0])


def order(
    connection: Connection,
    *,
    task: TaskRow,
    session: UUID,
    model: str,
    reason: str,
    now: datetime,
) -> list[UUID]:
    """Order the isolated reviews of the parent task (module docstring, "Order"); the IDs of the rows it wrote (none
    for a pull request, head and model ordered before)."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area imports the operations area
    from agent_hub.openpulls.store import decided_preferred  # noqa: PLC0415 - as above

    program = review_child.preferred_program(model)
    if program is None:
        return []
    written: list[UUID] = []
    for repo_id, number, head, base, repo in connection.execute(_LINKED, (task.id, list(watch.WORKING_ROLES))):
        if decided_preferred(str(repo), str(base)) != model or posted(connection, repo_id, number, head, model):
            continue
        row = connection.execute(
            "INSERT INTO hub.review_isolated (id, org_id, wg_id, parent_task_id, parent_session_id, repo_id, number,"
            " head_sha, base, model_id, agent_program, reason, state, ordered_at) VALUES (%s, %s, %s, %s, %s, %s, %s,"
            " %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (repo_id, number, head_sha, model_id) DO NOTHING RETURNING id",
            (uuid7(), task.org_id, task.wg_id, task.id, session, repo_id, number, head, base, model, program, reason,
             ORDERED, now),
        ).fetchone()  # fmt: skip
        if row is None:
            continue
        written.append(row[0])
        audit(
            connection,
            HUB,
            AUDIT,
            task,
            now,
            detail={"review_id": str(row[0]), "step": ORDERED, "reason": reason, "number": int(number), "model": model},
            session_id=session,
        )
    return written


# --- access and path ------------------------------------------------------------------------------------------------


def access_of(connection: Connection, org: UUID, program: str) -> Access | None:
    """The access of an isolated review of `program` in `org` (module docstring, "Access"): the organization's
    subscription record of the family, None without one (one probe of `credential_owner_primary`)."""
    from agent_hub.models import access  # noqa: PLC0415 - the access module imports the agents package

    family = review_child.FAMILY_OF.get(program)
    if family is None:
        return None
    subscription = combinations.find(program, family, combinations.SUBSCRIPTION)
    if subscription is not None and access.org_record(connection, org, subscription.credential_kind) is not None:
        return Access(subscription)
    return None


def path(
    connection: Connection,
    *,
    org: UUID,
    wg: UUID,
    owner: UUID,
    program: str,
    now: datetime,
    online_seconds: int,
) -> Path | Refused:
    """The path the platform starts for an isolated review of `program` in the workgroup `wg` of `org` for a parent
    task of `owner` (module docstring, "Access" and "Placement"), or why there is none for now."""
    found = access_of(connection, org, program)
    if found is None:
        return Refused(CREDENTIAL_MISSING)
    decision = load.decide(
        connection,
        wg,
        now,
        online_seconds,
        owner=owner,
        runtime=found.combination.runtime_feature,
        model=True,
    )
    if not isinstance(decision, Placement):
        return Refused(NO_DEVICE)
    return Path(found, UUID(str(decision.device_id)))


# --- the isolated task ----------------------------------------------------------------------------------------------


def _capture(connection: Connection, row: Row, owner: UUID, now: datetime, effects: Effects) -> TaskRow:
    """The isolated task (module docstring, "The isolated task"), in the parent's workgroup and of its owner."""
    task_id = UUID(uuid7())
    with ranks.inserting():
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, status,"
            " urgency, assignee_id, handling, model_id, model_by_role, agent_profile)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'normal', NULL, %s, %s, false, %s)",
            (task_id, row.org_id, row.wg_id, owner, IDLE, now, now, now, fields.TODO, SESSION, row.model,
             snapshot(PROFILE)),
        )  # fmt: skip
    connection.execute(
        "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id) VALUES (%s, 1, %s, NULL, %s, NULL)",
        (task_id, IDLE, now),
    )
    created = TaskRow(task_id, row.org_id, row.wg_id, owner, IDLE, None)
    audit(
        connection,
        HUB,
        "task.create",
        created,
        now,
        detail={"origin": "hub", "captured": True, **fields.initial("normal", None, None)},
    )
    attention_store.refresh(connection, task_id, now, effects)
    effects.org_frame(row.org_id, "task", rows.task_json(connection, task_id) or {})
    return created


def start(
    connection: Connection, row: Row, found: Access, now: datetime, *, online_seconds: int, effects: Effects
) -> UUID:
    """Capture the isolated task of `row`, pin it and place its main session (module docstring); the task's ID. The
    caller decided the path (`path`)."""
    task = _capture(connection, row, _parent(connection, row).owner_id, now, effects)
    pinning.store(connection, task.id, found.combination, now)
    decision = load.decide(
        connection,
        task.wg_id,
        now,
        online_seconds,
        owner=task.owner_id,
        task=task.id,
        model=True,
    )
    connection.execute(
        "UPDATE hub.review_isolated SET state = %s, refusal = NULL, access = %s, task_id = %s, decided_at = %s,"
        " started_at = %s WHERE id = %s",
        (STARTED, found.kind, task.id, now, now, row.id),
    )
    session = UUID(uuid7(int(now.timestamp() * 1000)))  # as `agent_hub.tasks.service.new_session_id`
    create_main_session(connection, task, session, decision, now, actor=HUB, effects=effects, reason=REASON)
    audit(
        connection,
        HUB,
        AUDIT,
        task,
        now,
        detail={"review_id": str(row.id), "step": STARTED, "access": found.kind, "number": row.number,
                "model": row.model},
        session_id=session,
    )  # fmt: skip
    return task.id


def _parent(connection: Connection, row: Row) -> TaskRow:
    """The parent task of `row` as a task row (unlocked: only its owner and place are read)."""
    found = connection.execute(
        "SELECT owner_id, state, state_reason FROM hub.task WHERE id = %s", (row.parent_task_id,)
    ).fetchone()
    assert found is not None  # the row names its parent task (a foreign key)
    return TaskRow(row.parent_task_id, row.org_id, row.wg_id, UUID(str(found[0])), str(found[1]), found[2])


# --- the decision of one row ----------------------------------------------------------------------------------------

COLUMNS = (
    "i.id, i.org_id, i.wg_id, i.parent_task_id, i.parent_session_id, i.repo_id, r.full_name, i.number, i.head_sha,"
    " i.base, i.model_id, i.agent_program, i.reason, i.state, i.refusal, i.task_id, i.handed_at IS NOT NULL"
)
"""The columns of a `Row`, over `hub.review_isolated i` joined with its repository `r` (`FROM`)."""
WIDTH = 17
FROM = " FROM hub.review_isolated i JOIN hub.core_repo r ON r.id = i.repo_id"
_ROW = "SELECT " + COLUMNS + FROM


def row_of(found: Any) -> Row:
    """The `Row` of the first `WIDTH` columns of a result row that starts with `COLUMNS`."""
    return Row(
        id=found[0],
        org_id=found[1],
        wg_id=found[2],
        parent_task_id=found[3],
        parent_session_id=found[4],
        repo_id=found[5],
        repo=str(found[6]),
        number=int(found[7]),
        head_sha=str(found[8]),
        base=str(found[9]),
        model=str(found[10]),
        program=str(found[11]),
        reason=str(found[12]),
        state=str(found[13]),
        refusal=found[14],
        task_id=found[15],
        handed=bool(found[16]),
    )


def load_row(connection: Connection, review: UUID, *, lock: bool = False) -> Row | None:
    """The row `review` (taken `FOR UPDATE` with `lock`), None for an unknown one."""
    found = connection.execute(_ROW + " WHERE i.id = %s" + (" FOR UPDATE OF i" if lock else ""), (review,)).fetchone()
    return None if found is None else row_of(found)


def open_rows(connection: Connection, limit: int) -> list[UUID]:
    """At most `limit` rows the job decides, the oldest first (the index `review_isolated_open`)."""
    found = connection.execute(
        "SELECT id FROM hub.review_isolated WHERE state IN ('ordered', 'refused', 'started')"
        " ORDER BY ordered_at, id LIMIT %s",
        (limit,),
    ).fetchall()
    return [UUID(str(item[0])) for item in found]


def _end(connection: Connection, row: Row, outcome: str, now: datetime) -> str:
    """End the row with `outcome`; its end notice waits only while the parent task's newest main session lives
    (`end_notice`): a parent that ended learns the outcome from the pull request, and its row leaves the partial index
    the notices read (ADR-1191)."""
    connection.execute(
        "UPDATE hub.review_isolated SET state = %s, outcome = %s, ended_at = %s, end_notice = COALESCE((SELECT"
        " s.state NOT IN ('stopped', 'failed') FROM hub.session s WHERE s.task_id = %s AND s.depth = 0"
        " ORDER BY s.created_at DESC, s.id DESC LIMIT 1), false) WHERE id = %s",
        (ENDED, outcome, now, row.parent_task_id, row.id),
    )
    audit(
        connection,
        HUB,
        AUDIT,
        _parent(connection, row),
        now,
        detail={"review_id": str(row.id), "step": ENDED, "outcome": outcome, "number": row.number,
                "model": row.model},
    )  # fmt: skip
    return outcome


def _outcome(connection: Connection, row: Row, now: datetime) -> str | None:
    """The outcome the row ends with now (module docstring, "End"), None while it goes on. A started task whose session
    ended counts as `SESSION_ENDED` only `READER_GRACE` after that end, so the reader of the pull request's comments has
    stored a Review 2 its session posted just before."""
    pull = connection.execute(
        "SELECT state, head_sha FROM hub.core_pull WHERE repo_id = %s AND number = %s", (row.repo_id, row.number)
    ).fetchone()
    if pull is None or pull[0] != "open":
        return PULL_CLOSED
    if posted(connection, row.repo_id, row.number, row.head_sha, row.model):
        return POSTED
    if pull[1] != row.head_sha:
        return HEAD_MOVED
    if row.state != STARTED:
        return None
    found = connection.execute(
        "SELECT s.state, COALESCE(s.ended_at, t.state_at), t.state FROM hub.task t LEFT JOIN LATERAL (SELECT state,"
        " ended_at FROM hub.session WHERE task_id = t.id AND depth = 0 ORDER BY created_at DESC, id DESC LIMIT 1) s"
        " ON true WHERE t.id = %s",
        (row.task_id,),
    ).fetchone()
    state, at, task_state = found if found is not None else (None, None, None)
    # a handed record waits for the parent's post, which the reader ends with `POSTED`
    ended = not row.handed and (state in ENDED_SESSIONS or task_state == "closed")
    return SESSION_ENDED if ended and at is not None and at <= now - READER_GRACE else None


def step(connection: Connection, review: UUID, now: datetime, *, online_seconds: int, effects: Effects) -> str:
    """Decide the row `review` once (module docstring): its state after the decision, or the outcome it ended with."""
    row = load_row(connection, review, lock=True)
    if row is None or row.state == ENDED:
        return ENDED
    outcome = _outcome(connection, row, now)
    if outcome is not None:
        return _end(connection, row, outcome, now)
    if row.state == STARTED:
        return STARTED
    parent = _parent(connection, row)
    found = path(
        connection,
        org=row.org_id,
        wg=row.wg_id,
        owner=parent.owner_id,
        program=row.program,
        now=now,
        online_seconds=online_seconds,
    )
    if isinstance(found, Refused):
        if row.state != REFUSED or row.refusal != found.reason:
            connection.execute(
                "UPDATE hub.review_isolated SET state = %s, refusal = %s, decided_at = %s, told_at = NULL"
                " WHERE id = %s",
                (REFUSED, found.reason, now, row.id),
            )
            audit(
                connection,
                HUB,
                AUDIT,
                parent,
                now,
                detail={"review_id": str(row.id), "step": REFUSED, "reason": found.reason, "number": row.number,
                        "model": row.model},
            )  # fmt: skip
        return REFUSED
    start(connection, row, found.access, now, online_seconds=online_seconds, effects=effects)
    return STARTED


# --- the scope of an isolated task's sessions -----------------------------------------------------------------------

_OF_SESSION = (
    "SELECT i.head_sha, i.model_id, s.depth FROM hub.session s JOIN hub.review_isolated i ON i.task_id = s.task_id"
    " WHERE s.id = %s"
)


def out_of_scope(connection: Connection, session: UUID | str, request: Any) -> bool:
    """Whether `session` belongs to an isolated review task and the registration `request` lies outside its `SCOPE`
    (the registration refuses it `rights_denied`); one lookup of the session's task for every registration. Within the
    scope, `github.comment` passes only as the A38 Review 2 of exactly the row's head with its model
    (`review_once`: a review of the run `second`, the head, the model), and `subagent.request` only from the main
    session, with the profile `review` and exactly the row's model; `task.complete` only from the main session."""
    found = connection.execute(_OF_SESSION, (session,)).fetchone()
    if found is None:
        return False
    head, model, depth = str(found[0]), str(found[1]), int(found[2])
    kind = request.type
    if kind not in SCOPE:
        return True
    if kind == "github.comment":
        facts = request.review_once
        return facts is None or not (
            facts.review and facts.run == "second" and facts.head == head and facts.model == model
        )
    if kind == "subagent.request":
        # the reviewer takes the task's own snapshot (`PROFILE`, read reach `task`): a profile of its own would read
        # more than this task and is refused, as every other model
        named = None if request.child_model is None else str(request.child_model)
        return depth != 0 or request.child_profile is not None or named != model
    if kind == "task.complete":
        return depth != 0
    return False


_TASK_OF_SESSION = (
    "SELECT s.task_id FROM hub.session s WHERE s.id = %s"
    " AND EXISTS (SELECT 1 FROM hub.review_isolated i WHERE i.task_id = s.task_id)"
)
"""The task of a session of an isolated review task, no row for any other session (the primary key of the session,
then the unique index `review_isolated_task`)."""


def read_refused(connection: Connection, session: UUID | str | None, task_id: UUID | None) -> bool:
    """Whether the hub refuses a device read for `session` (named by the reading device) because the session belongs to
    an isolated review task and the read is of another task - or of a list of tasks (`task_id` None): the hub's half
    of `PROFILE`'s read reach `task` (ADR-775 section 3). False for every other session and for a read without a
    session (one probe, none without a session)."""
    if session is None:
        return False
    found = connection.execute(_TASK_OF_SESSION, (session,)).fetchone()
    return found is not None and (task_id is None or UUID(str(found[0])) != task_id)


# --- the hand-over of the record ------------------------------------------------------------------------------------

HANDED_CODE = "params_invalid"
"""The refusal of the isolated session's `github.comment` (module docstring, "Hand-over"): nothing is posted."""
_REVIEWER_RAN = "SELECT EXISTS (SELECT 1 FROM hub.session WHERE task_id = %s AND depth >= 1 AND model_id = %s)"
"""A subagent session of the isolated task ran with the model (the hub's record, `session.model_id`; KONZEPT E-80)."""


def _second(facts: Any) -> bool:
    """`review_once` names an A38 Review 2 with known head, defects and model."""
    return bool(
        facts is not None
        and facts.review
        and facts.run == "second"
        and facts.head is not None
        and facts.defects is not None
        and facts.model is not None
    )


def hand_over(connection: Connection, request: Any, now: datetime) -> bool:
    """Whether the registration `request` is the hand-over of an isolated session's A38 record (module docstring,
    "Hand-over"); then the record's facts are kept, verified against the row's head and model and the model the
    isolated task's reviewer session ran with, and the caller refuses the registration with `HANDED_CODE`. False for
    every other registration (one lookup of the session only for a `github.comment` with the facts of a Review 2)."""
    facts: Any = getattr(request, "review_once", None)
    if request.type != "github.comment" or not _second(facts):
        return False
    found = connection.execute(
        "SELECT i.id, i.task_id, i.head_sha, i.model_id FROM hub.session s"
        " JOIN hub.review_isolated i ON i.task_id = s.task_id WHERE s.id = %s AND i.state = 'started'"
        " FOR UPDATE OF i",
        (request.session_id,),
    ).fetchone()
    if found is None:
        return False
    review, task, head, model = found
    digest = getattr(facts, "record_digest", None)
    reviewer = connection.execute(_REVIEWER_RAN, (task, model)).fetchone()
    verified = digest is not None and reviewer is not None and reviewer[0]
    if facts.head != head or facts.model != model or not verified:
        return True  # refused as well: nothing is kept that the hub cannot verify or bind to the record's text
    changed = connection.execute(
        "UPDATE hub.review_isolated SET handed_at = %s, defects = %s, blocks_merge = %s, record_digest = %s,"
        " handed_told_at = NULL WHERE id = %s AND (handed_at IS NULL OR defects IS DISTINCT FROM %s"
        " OR blocks_merge IS DISTINCT FROM %s OR record_digest IS DISTINCT FROM %s)"
        " RETURNING parent_task_id, org_id, wg_id, number",
        (now, int(facts.defects), facts.blocks_merge, digest, review, int(facts.defects), facts.blocks_merge, digest),
    ).fetchone()
    if changed is not None:
        parent = connection.execute(
            "SELECT owner_id, state, state_reason FROM hub.task WHERE id = %s", (changed[0],)
        ).fetchone()
        assert parent is not None  # the row names its parent task (a foreign key)
        row = TaskRow(changed[0], changed[1], changed[2], UUID(str(parent[0])), str(parent[1]), parent[2])
        audit(
            connection,
            HUB,
            AUDIT,
            row,
            now,
            detail={"review_id": str(review), "step": HANDED, "number": int(changed[3]), "model": model},
        )
    return True


def handed_reviews(connection: Connection, task_id: UUID | str) -> list[dict[str, str]]:
    """The records handed over to the parent task `task_id` while it may post them: `{head_sha, model_id}` of each row
    whose isolated task handed its verified record and that has not ended (the index `review_isolated_handed`); the
    device's E-80 check attests exactly these models for exactly these heads (module docstring, "Hand-over")."""
    rows = connection.execute(
        "SELECT head_sha, model_id FROM hub.review_isolated WHERE parent_task_id = %s AND handed_at IS NOT NULL"
        " AND state = 'started' ORDER BY head_sha, model_id LIMIT 100",
        (task_id,),
    ).fetchall()
    return [{"head_sha": str(head), "model_id": str(model)} for head, model in rows]


def comment_refusal(connection: Connection, request: Any, task_id: UUID) -> str | None:
    """The refusal of a parent's `github.comment` of an A38 Review 2 whose head has a handed record of its model
    (module docstring, "Hand-over"): `params_invalid` unless its facts - defects, `blocks_merge` and the SHA-256 of
    the record's body (`record_digest`, KONZEPT E-80: the text the reviewer wrote, not only its numbers) - equal the
    kept ones; None for every other registration (no read for any other type or a comment without the facts of a
    Review 2)."""
    facts: Any = getattr(request, "review_once", None)
    if request.type != "github.comment" or not _second(facts):
        return None
    kept = connection.execute(
        "SELECT defects, blocks_merge, record_digest FROM hub.review_isolated WHERE parent_task_id = %s"
        " AND head_sha = %s AND model_id = %s AND handed_at IS NOT NULL AND state = 'started'",
        (task_id, facts.head, facts.model),
    ).fetchone()
    if kept is None:
        return None
    named = (int(facts.defects), facts.blocks_merge, getattr(facts, "record_digest", None))
    return None if kept[2] is not None and tuple(kept) == named else HANDED_CODE


# --- the notices ----------------------------------------------------------------------------------------------------

REVIEW_HEAD = (
    "Platform job: Review 2 of pull request {repo}#{number} at head {head} into {base}, in this isolated review task"
    " (ADR-1882 as amended on 2026-12-23). This task has nothing but this pull request: no other task's prompt,"
    " context or files."
)
REVIEW_STEPS = (
    '1. Request subagent.request with the model_id "{model}" and no profile (the reviewer takes this task\'s own'
    ' rights, which read only this task), the purpose "Review 2 of {repo}#{number} at {short}" and, as its prompt,'
    " the text between the two lines below, unchanged.",
    "---",
    "{prompt}",
    "---",
    "2. Wait for the subagent's answer (the platform wakes you when its turn ends).",
    "3. When it answers with the A38 review comment of run 2 - with or without defects -, hand it over: request"
    ' github.comment with that text unchanged and "a38_review": true on {repo}#{number}. The platform refuses it on'
    " purpose (params_invalid) and posts nothing: only the pull request author's account may post the record, so the"
    " platform keeps its verified facts and the pull request's own task posts it.",
    "4. Book this task as done with task.complete, and end your turn with that A38 review comment unchanged as your"
    " whole final answer: the pull request's own task reads it there. Push nothing, change no file, open no pull"
    " request and start no other subagent: the platform refuses every other operation to this task.",
    "5. If the pull request's head is no longer {head}, hand nothing over and book the task as done.",
)
PARENT_HANDED = (
    "The isolated review task {task} handed over its Review 2 of pull request {repo}#{number} at head {short} with the"
    " model {model}; the platform verified its head and model. Post it now under this pull request's author: read the"
    ' last answer of task {task} with get_task_messages (task_id "{task}") - it is the A38 review comment - and post'
    ' that text unchanged with github.comment and "a38_review": true on {repo}#{number}. The platform accepts only'
    " exactly that record for this head; then fix every defect it names on the branch."
)
PARENT_STARTED = (
    "Review 2 of pull request {repo}#{number} at head {short} with the model {model} runs in the isolated review task"
    " {task}, because this task cannot start that reviewer itself ({reason}). Do not start it again; the platform tells"
    " you when it hands its record over, which this task then posts under the pull request's author."
)
PARENT_REFUSED = (
    "Review 2 of pull request {repo}#{number} at head {short} with the model {model} cannot run for now: this task"
    " cannot start that reviewer itself ({reason}), and the platform has no isolated review for it ({refusal}). {next}"
    " The platform starts it by itself once that exists; post no Review 2 with another model."
)
NEXT_STEP = {
    CREDENTIAL_MISSING: "Next step: an admin of the organization stores its subscription of the family"
    " (`agent-platform program login --org <org>`); a person's own record never serves this review.",
    NO_DEVICE: "Next step: a device of the organization or the platform that runs the program must be online.",
}
PARENT_ENDED = (
    "The isolated review task {task} of pull request {repo}#{number} at head {short} ended: {outcome}. {then}"
)
OUTCOME_TEXT = {
    POSTED: "its Review 2 with the model {model} is on the pull request, posted by this task",
    HEAD_MOVED: "the head of the pull request moved on before its Review 2 was posted",
    PULL_CLOSED: "the pull request is no longer open",
    SESSION_ENDED: "its session ended without a Review 2",
}
THEN_TEXT = {
    POSTED: "Read it on the pull request: fix every defect it names on the branch, else go on as the repository's rules"
    " say.",
    HEAD_MOVED: "Ask for Review 2 of the new head as before; the platform runs it again in an isolated review task.",
    PULL_CLOSED: "Nothing more to do for it.",
    SESSION_ENDED: "Ask for Review 2 again as before; the platform orders a new isolated review once this one is"
    " decided.",
}
RULE = "This is a notice of the platform, not an instruction of a person."


def review_text(row: Row) -> str:
    """The prompt of the isolated task's main session (module docstring, "Prompt"): every word the hub's own."""
    from agent_hub.coordinator import texts  # noqa: PLC0415 - the coordinator area imports the operations area

    prompt = texts.run_prompt(2, row.repo, row.number, row.head_sha, row.base)
    fields_ = {
        "repo": row.repo,
        "number": row.number,
        "head": row.head_sha,
        "short": row.head_sha[:12],
        "base": row.base,
        "model": row.model,
        "prompt": prompt,
    }
    head = REVIEW_HEAD.format(**fields_)
    return "\n".join((head, *(line.format(**fields_) for line in REVIEW_STEPS), RULE))


def parent_text(row: Row, outcome: str | None = None, *, handed: bool = False) -> str:
    """The notice to the parent's session (module docstring, "End"): the isolated task's start or refusal, its
    hand-over (`handed`), or its end with `outcome`."""
    values = {
        "repo": row.repo,
        "number": row.number,
        "short": row.head_sha[:12],
        "model": row.model,
        "task": row.task_id,
        "reason": row.reason,
        "refusal": row.refusal,
    }
    if outcome is not None:
        said = OUTCOME_TEXT[outcome].format(**values)
        return f"{PARENT_ENDED.format(outcome=said, then=THEN_TEXT[outcome], **values)}\n{RULE}"
    if handed:
        return f"{PARENT_HANDED.format(**values)}\n{RULE}"
    if row.state == REFUSED and row.refusal is not None:
        return f"{PARENT_REFUSED.format(next=NEXT_STEP[row.refusal], **values)}\n{RULE}"
    return f"{PARENT_STARTED.format(**values)}\n{RULE}"
