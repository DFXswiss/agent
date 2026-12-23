"""The isolated review task of Review 2 (ADR-1882 as amended on 2026-12-23).

The hub decides the Review 2 model per base (`agent_hub.automerge.rules.policy.decide`): once a base's preferred model
is in effect, a Review 2 of another model is refused at the merge. Whether a task may start that reviewer itself is
decided per task (`agent_hub.agents.review_child.decide`, check H4b of `agent_hub.operations.register`): never for a
task that read production logs (ADR-775 section 3: its sessions stay with Anthropic), never without a record of the
family (the organization's, else the owner's own), and only on a device that runs the program. Before this amendment
such a task could produce no Review 2 the merge accepts at all. Now the hub runs that Review 2 for it in an isolated
review task:

**Order** (`order`, in the registration's transaction). When the hub refuses a task's review subagent of a base's
preferred model (`LOGS`, `CREDENTIAL`), or accepts it but finds no device for it (`NO_DEVICE`), it orders one isolated
review for every open pull request of a core repository linked to the task in a working role or by its title whose base
decides exactly that model now (`agent_hub.openpulls.store.decided_preferred`) and whose head has no counted Review 2
of the model (`posted`): a row of `hub.review_isolated` with the pull request's repository, number, head and base, the
model, its program and the reason, once per pull request, head and model (`review_isolated_head`). The hub takes these
facts from its own rows of the pull requests (`hub.core_pull`, read in the clear, ADR-1137); nothing of the
registration's sealed parameters - the subagent's prompt - is read or kept, and nothing of the parent task's context.
The refusal of the registration itself stays as it is: the parent session never gets a session of another provider.

**Access** (`access_of`): the organization's primary subscription record of the family (`access.org_record`,
`ORG`; an organization holds only a subscription of the family, ADR-1882 amendment of 2026-12-21), else the parent
task owner's own record of it - subscription first, then API key - for the owner's own task, as decision 4 takes it
(`OWNER`; a task refused only for its production logs or for no device), else the oldest standing consent
(`hub.review_consent`) of an active member of the organization who holds an own record of the family (`CONSENT`). A
person's record serves another person's task only with that person's recorded consent, never otherwise. Without any of
them the row is `refused` with `CREDENTIAL_MISSING`.

**Placement** (`start`): any device the scheduler offers for the workgroup that runs the program (`load.decide` with the
isolated task's pin, `load.runtime_of`), never bound to the parent's device; for a consent the scheduler places only
where the consenting person's records open (`owner`). None: `refused` with `NO_DEVICE`. A refused row is decided again
by every later pass: a record, a consent or a device that comes later starts it then.

**The isolated task** (`_capture`, `start`): a task of the parent's workgroup and owner - so its GitHub operations act
with the same identity as the parent's and the merge rule counts its Review 2 exactly as it would count the parent's
(it binds to the head and the model, never to the task) -, untitled (the hub seals nothing), handled as a session,
pinned to the program, its family and the access kind (`hub.task_combination`) with the model as its chosen model, and
one main session placed by the scheduler (first transition reason `REASON`). With a consent the sessions of the task run
as the consenting person (`hub.session.owner_id`, `session_owner`), so the access decision, the quota keys and the
device's record are that person's; the task stays the parent owner's. The task never read production logs (it is new),
and its sessions register only `SCOPE` (`out_of_scope`, check H2 of the registration): the review reads of
`review_child.SCOPE`, one review subagent of exactly the model with the profile `review` from the main session,
`github.comment` only as the A38 Review 2 of exactly the head with the model, and `task.complete`. No production data,
mailbox, chat, vault, web request, laptop or any other subagent.

**Prompt** (`review_text`, listed by `agent_hub.notices.pull` once the session's start ended its turn): the hub writes
every word from the row's fields - the repository, number, head, base and model - and the fixed review prompt of run 2
(`agent_hub.coordinator.texts.run_prompt`). The session starts the reviewer, posts its A38 comment unchanged with
`github.comment` and `"a38_review": true` (the guard's parser and the platform's model check of KONZEPT E-80 judge it
as every other Review 2; the merge rule and the A38 guard are unchanged), and books the task as done.

**End** (`step`): `ended` with `POSTED` once the hub's reader stored a counted Review 2 of the model at the head
(`hub.core_review`, the author's, as the guard selects it), `HEAD_MOVED` or `PULL_CLOSED` when the pull request moved
on, `SESSION_ENDED` when the isolated task's newest main session ended without it. The parent's session is told the
isolated task's ID when the row is decided (started or refused) and its end (`parent_text`, the same notice kind), so
no person is needed; the texts name only the pull request, the isolated task, the model and a reason code.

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
"""Why the parent task could not start the reviewer itself (`reason`), and why an isolated review is refused for now
(`refusal`: only the last two)."""
ORDERED, STARTED, REFUSED, ENDED = "ordered", "started", "refused", "ended"
ORG, OWNER, CONSENT = "org", "owner", "consent"
POSTED, HEAD_MOVED, SESSION_ENDED, PULL_CLOSED = "posted", "head_moved", "session_ended", "pull_closed"
REASON = "platform_review_isolated"
"""The reason of the first transition of the isolated task's main session."""
AUDIT = "pr.review_isolated"
CONSENT_AUDIT = "org.review_consent"
FAMILIES = ("openai",)
"""The families a consent may name: those of `review_child.FAMILY_OF`."""
SCOPE = review_child.SCOPE | {"github.comment", "subagent.request", "task.complete"}
"""The operations a session of an isolated review task may register (module docstring); `github.comment` and
`subagent.request` only in the narrow form `out_of_scope` checks."""
REVIEW_PROFILE = review_child.PROFILE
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
    access_person: UUID | None


@dataclass(frozen=True)
class Access:
    """The access an isolated review runs on (`access_of`): the combination, `ORG` or `CONSENT`, and the consenting
    person (None for the organization's record)."""

    combination: Combination
    kind: str
    person: UUID | None = None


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

_CONSENTED = (
    "SELECT c.user_id FROM hub.review_consent c JOIN hub.org_member m ON m.org_id = c.org_id"
    " AND m.principal_id = c.user_id AND m.kind = 'user' AND m.removed_seq IS NULL"
    " WHERE c.org_id = %s AND c.family = %s AND c.revoked_at IS NULL"
    " AND EXISTS (SELECT 1 FROM hub.credential r WHERE r.owner_id = c.user_id AND r.kind = %s AND r.is_primary)"
    " ORDER BY c.given_at, c.id LIMIT 1"
)
"""The oldest standing consent of an active member of the organization who holds a primary record of the kind (the
index `review_consent_org`, then the unique index of the records by owner and kind)."""


def access_of(connection: Connection, org: UUID, program: str, owner: UUID) -> Access | None:
    """The access of an isolated review of `program` in `org` for a parent task of `owner` (module docstring,
    "Access"); None without one."""
    from agent_hub.models import access  # noqa: PLC0415 - the access module imports the agents package

    family = review_child.FAMILY_OF.get(program)
    if family is None:
        return None
    subscription = combinations.find(program, family, combinations.SUBSCRIPTION)
    if subscription is not None and access.org_record(connection, org, subscription.credential_kind) is not None:
        return Access(subscription, ORG)
    for kind in (combinations.SUBSCRIPTION, combinations.API_KEY):
        found = combinations.find(program, family, kind)
        if found is not None and access.has_record(connection, owner, found.credential_kind):
            return Access(found, OWNER)  # the owner's own record for the owner's own task, as decision 4 takes it
    for kind in (combinations.SUBSCRIPTION, combinations.API_KEY):
        found = combinations.find(program, family, kind)
        if found is None:
            continue
        row = connection.execute(_CONSENTED, (org, family, found.credential_kind)).fetchone()
        if row is not None:
            return Access(found, CONSENT, UUID(str(row[0])))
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
    found = access_of(connection, org, program, owner)
    if found is None:
        return Refused(CREDENTIAL_MISSING)
    decision = load.decide(
        connection,
        wg,
        now,
        online_seconds,
        owner=found.person or owner,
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
            " urgency, assignee_id, handling, model_id, model_by_role)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'normal', NULL, %s, %s, false)",
            (task_id, row.org_id, row.wg_id, owner, IDLE, now, now, now, fields.TODO, SESSION, row.model),
        )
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
        owner=found.person or task.owner_id,
        task=task.id,
        model=True,
    )
    connection.execute(
        "UPDATE hub.review_isolated SET state = %s, refusal = NULL, access = %s, access_person = %s, task_id = %s,"
        " decided_at = %s, started_at = %s WHERE id = %s",
        (STARTED, found.kind, found.person, task.id, now, now, row.id),
    )
    session = UUID(uuid7(int(now.timestamp() * 1000)))  # as `agent_hub.tasks.service.new_session_id`
    create_main_session(
        connection, task, session, decision, now, actor=HUB, effects=effects, reason=REASON, owner=found.person
    )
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


def session_owner(connection: Connection, task_id: UUID) -> UUID | None:
    """The person the sessions of an isolated review task run as when it runs on a consent (module docstring), None
    for every other task: one probe of the unique index `review_isolated_task`."""
    row = connection.execute(
        "SELECT access_person FROM hub.review_isolated WHERE task_id = %s AND access = 'consent'", (task_id,)
    ).fetchone()
    return None if row is None else UUID(str(row[0]))


# --- the decision of one row ----------------------------------------------------------------------------------------

COLUMNS = (
    "i.id, i.org_id, i.wg_id, i.parent_task_id, i.parent_session_id, i.repo_id, r.full_name, i.number, i.head_sha,"
    " i.base, i.model_id, i.agent_program, i.reason, i.state, i.refusal, i.task_id, i.access_person"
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
        access_person=found[16],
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
    connection.execute(
        "UPDATE hub.review_isolated SET state = %s, outcome = %s, ended_at = %s WHERE id = %s",
        (ENDED, outcome, now, row.id),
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
    if found is None:
        return None
    ended = found[0] in ENDED_SESSIONS or found[2] == "closed"
    return SESSION_ENDED if ended and found[1] is not None and found[1] <= now - READER_GRACE else None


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
        named = None if request.child_model is None else str(request.child_model)
        return depth != 0 or request.child_profile != REVIEW_PROFILE or named != model
    if kind == "task.complete":
        return depth != 0
    return False


# --- the notices ----------------------------------------------------------------------------------------------------

REVIEW_HEAD = (
    "Platform job: Review 2 of pull request {repo}#{number} at head {head} into {base}, in this isolated review task"
    " (ADR-1882 as amended on 2026-12-23). This task has nothing but this pull request: no other task's prompt,"
    " context or files."
)
REVIEW_STEPS = (
    '1. Request subagent.request with the model_id "{model}", the profile "review", the purpose "Review 2 of'
    ' {repo}#{number} at {short}" and, as its prompt, the text between the two lines below, unchanged.',
    "---",
    "{prompt}",
    "---",
    "2. Wait for the subagent's answer (the platform wakes you when its turn ends).",
    "3. When it answers with the A38 review comment of run 2 - with or without defects -, post that text unchanged with"
    ' github.comment and "a38_review": true on {repo}#{number}; change nothing in it and post nothing else.',
    "4. Then book this task as done with task.complete. Push nothing, change no file, open no pull request, comment"
    " nothing else and start no other subagent: the platform refuses every other operation to this task.",
    "5. If the pull request's head is no longer {head}, post nothing and book the task as done.",
)
PARENT_STARTED = (
    "Review 2 of pull request {repo}#{number} at head {short} with the model {model} runs in the isolated review task"
    " {task}, because this task cannot start that reviewer itself ({reason}). Do not start it again; the platform tells"
    " you when it ended. Fix nothing for it unless its comment on the pull request names defects."
)
PARENT_REFUSED = (
    "Review 2 of pull request {repo}#{number} at head {short} with the model {model} cannot run for now: this task"
    " cannot start that reviewer itself ({reason}), and the platform has no isolated review for it ({refusal}). {next}"
    " The platform starts it by itself once that exists; post no Review 2 with another model."
)
NEXT_STEP = {
    CREDENTIAL_MISSING: "Next step: an admin of the organization logs its subscription of the family in"
    " (`agent-platform program login --org <org>`), the task's owner logs an own one in (`agent-platform program"
    " login`), or a member who holds an own record gives consent (`agent-platform review consent give --org <org>`).",
    NO_DEVICE: "Next step: a device of the organization or the platform that runs the program must be online.",
}
PARENT_ENDED = (
    "The isolated review task {task} of pull request {repo}#{number} at head {short} ended: {outcome}. {then}"
)
OUTCOME_TEXT = {
    POSTED: "its Review 2 with the model {model} is on the pull request",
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


def parent_text(row: Row, outcome: str | None = None) -> str:
    """The notice to the parent's session (module docstring, "End"): the isolated task's start or refusal, or its
    end with `outcome`."""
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
    if row.state == REFUSED and row.refusal is not None:
        return f"{PARENT_REFUSED.format(next=NEXT_STEP[row.refusal], **values)}\n{RULE}"
    return f"{PARENT_STARTED.format(**values)}\n{RULE}"
