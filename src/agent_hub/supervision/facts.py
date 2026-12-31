"""The facts of the hub's supervision of a task (ADR-1490 section 1), read from the hub's own tables only.

- The newest input of a person is the one definition of the attention record and of the system's booking
  (`agent_hub.attention.store.person_input`): a prompt event or a turn a person typed into the pane; a prompt of the
  platform is none.
- The turn end is the newest `idle` of the newest main session after its newest `working` that has no reason, or the
  reason of a turn the model provider refused (`MODEL_STOP_REASONS`, ADR-4581: such a turn ended without a reason
  before the runner named its class, and the supervision goes on as it did): the
  guest's `Stop` hook ends a turn so (`agent_guest.hook_addons.idle`); a credit, budget or quota pause, a cut of the
  device and an ended start carry a reason, and a stop of a person ends the session (`stopping`, `stopped`).
- A stop or an interrupt of a person is read as the platform's failover reads it (`agent_hub.sessions.failover.held`).
- The attention record is derived now (`agent_hub.attention.derive`), so the decision never reads a stale record.
- The pull requests are those of ADR-1137's state of the core repositories (`hub.core_pull`) that the task changed
  after the newest input of a person: a link of the task (`hub.core_pull_task`) with a role that moves the head
  (`HEAD_ROLES`) at a later time. A link the task only read, commented or reviewed, a link from the title and a
  pull request the task changed only before that input are not taken: an open draft alone is never work. Of those, a
  pull request that is merged or closed, a release pull request and one whose current head is in a conflict GitHub
  reports for it (the watch of ADR-608 and the fix of ADR-1088 tell that) are left out, and so is a pull request of a
  repository that is listed but not coordinated (`hub.core_repo.coordinated` false: the hub reads it only for the
  overview of ADR-1516, and no coordination of A38 takes it, the guard of ADR-1517 neither; links written while it
  was a core repository stay, E-66, and must not wake a session for it). A conflict stored at the current head that
  is not current (`mergeable_current` false: every push to the base sets it so for all its open pull requests until
  GitHub answers again, `agent_hub.pulls.handoff`) keeps the pull request with `Pull.conflicted`: the rule holds the
  decision for it (`rules.case`) and never takes it for a case. The reviews are the newest
  record of each run at the current head (`hub.core_review`), as the coordinator mode reads them - of the review
  records while the switch `records_decide` is on, of the comments while it is off (`review_source.row`): where the
  approval policy names the model of Review 2 for the base, the newest Review 2 only when it is of that model or
  invalid, never
  an older one in its place (`review2_of`); a
  head that counts none while a valid Review 2 record's model was never read leaves the pull request unread.
- For a task in the working mode `coordinator` only the pull requests the mode gives no job count - handed back to the
  task, or with a head that adds nothing to its base -, each marked `Pull.handed`
  (`agent_hub.coordinator.store.left_to_task`): the mode runs every other one, which is then neither a case nor unread.
  One the mode runs for another task than the one decided is left out for every task (`driven_by_other`): that task's
  session gets the hub's jobs of it, so the supervision wakes no second one.
- A pull request is read since the turn end when the hub wrote its row since then (`hub.core_pull.read_at`, written
  only when the reader or a `pull_request` webhook rewrites the row, never by the write of a check or of a push of the
  base, `agent_hub.pulls.handoff`) or a reconciliation of its repository that started since then
  completed (`hub.core_repo.reconciled_at`, while the repository has no `read_error` and no `read_failure`). The
  reader writes that mark with the reconciliation's start time only once every page was answered and every pull
  request it queued because its state differed was written (`agent_hub.pulls.reader`, `store.write_reconciled`); a
  pass a hold of the rate guard or a failure ended leaves it as it was. `hub.core_repo.read_at` is no such proof: the
  reader writes it with the repository's facts after the first page, while the differing pull requests may still wait
  in its queue. A completed reconciliation lists every open pull request and rewrites the ones whose state differs,
  so an unchanged row keeps its older `read_at` and still counts as read. A reader that is not configured, failed or
  has not completed a reconciliation since the turn end leaves it unread (`Facts.unread`).
- While the switch `open_pull_guard` is on, a pull request is `guarded` when the guard of ADR-1517 ordered a notice or
  a start for any task at exactly its current head (`hub.core_pull_order`, the index `core_pull_order_head`): that
  head is the guard's, and the supervision does not wake a session for it again (`rules.case`, the owner's decision
  of 2026-12-17, option A). The guard orders for the pull request's responsible task, which need not be the task the
  supervision decides (a task that pushed to, rebased or resolved the conflicts of another task's pull request), so
  the skip is per pull request and head, whatever the task. With the switch off no order counts, whatever rows exist.
- Before the caller reads the facts with the guard's orders it holds the lock of every open pull request whose head the
  task moved (`lock_pulls`, `PULL_LOCK`), tried and never waited for; the guard takes the same lock of the pull request
  it decides before it reads the supervision's rows (`agent_hub.openpulls.store.step`). So of two decisions of one
  pull request at once, for the same task or for two, one skips it and decides on its next pass, after the other
  committed its wake or its order (ADR-1490 section 5).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.derive import RUNNING_OPERATION_STATES, derive
from agent_hub.attention.store import person_input, read_inputs_all
from agent_hub.coordinator import texts
from agent_hub.coordinator.store import driven_by_other, left_to_task, review2_unread, reviews_of
from agent_hub.pulls import review_source
from agent_hub.pulls.overview import NO_JIT
from agent_hub.sessions import failover
from agent_hub.sessions.derive import MODEL_STOP_REASONS

from .rules import Facts, Pull

Connection = psycopg.Connection[Any]
HEAD_ROLES = ("created", "pushed", "resolved_conflicts", "rebased")
"""The roles of a task's link that move the pull request's head (`hub.core_pull_task.role`, ADR-650)."""
_TASK = (
    "SELECT t.state <> 'closed', EXISTS (SELECT 1 FROM hub.task_mode m WHERE m.task_id = t.id"
    " AND m.mode = 'coordinator' AND m.state = 'on'), {person},"
    " EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = t.id AND o.state = ANY(%s))"
    " FROM hub.task t WHERE t.id = %s"
)
_STOPS = ", ".join(f"'{reason}'" for reason in sorted(MODEL_STOP_REASONS))
"""The reasons of an `idle` that ended a turn the model provider refused (ADR-4581): a turn end like one without a
reason, as it was before the runner named the class."""
_SESSION = (
    "SELECT s.id, s.state, (SELECT i.received_at FROM hub.session_transition i WHERE i.session_id = s.id"
    f" AND i.state = 'idle' AND (i.reason IS NULL OR i.reason IN ({_STOPS}))"
    " AND i.seq > COALESCE((SELECT max(w.seq) FROM hub.session_transition w"
    " WHERE w.session_id = s.id AND w.state = 'working'), 0) ORDER BY i.seq DESC LIMIT 1)"
    " FROM hub.session s WHERE s.task_id = %s AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
)
_REVIEW = (
    "(SELECT v.result FROM hub.core_review v WHERE v.repo_id = p.repo_id AND v.number = p.number"
    " AND v.head_sha = p.head_sha AND v.run = 1 AND {source}"
    " ORDER BY v.at DESC, v.comment_id DESC, v.id DESC LIMIT 1)"
)
"""The result of the newest Review 1 of the head of the source the switch `records_decide` names (`review_source.row`):
a review record while on, a comment while off; the rows of the other source are history and count for nothing."""
_REVIEWS2 = (
    "ARRAY(SELECT ARRAY[v.result, v.model, v.model_read::text] FROM hub.core_review v WHERE v.repo_id = p.repo_id"
    " AND v.number = p.number AND v.head_sha = p.head_sha AND v.run = 2 AND {source}"
    " ORDER BY v.at DESC, v.comment_id DESC, v.id DESC)"
)
"""Every Review 2 of the head of the source `_REVIEW` names, with its model and whether the model was read, the newest
first: which one counts is the coordinator's rule (`review2_of`)."""
_PULLS_OF = (
    "SELECT DISTINCT ON (p.id) p.id, r.full_name, p.number, p.head_sha,"
    " GREATEST(p.read_at, CASE WHEN r.read_error IS NULL AND r.read_failure IS NULL THEN r.reconciled_at END), "
    + _REVIEW
    + ", "
    + _REVIEWS2
    + ", p.base, (%s AND EXISTS (SELECT 1 FROM hub.core_pull_order o WHERE o.repo_id = p.repo_id"
    " AND o.number = p.number AND o.head_sha = p.head_sha AND o.kind IN ('notice', 'start'))),"
    " (p.mergeable = 'conflict' AND p.mergeable_head_sha = p.head_sha), "
    + left_to_task(task="ct.task_id", repo="r.full_name", repo_id="p.repo_id", number="p.number")
    + " FROM hub.core_pull_task ct JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE ct.task_id = %s AND ct.role = ANY(%s) AND ct.at > %s AND r.full_name IS NOT NULL AND r.unlisted_at IS NULL"
    " AND r.coordinated"
    " AND p.state = 'open' AND NOT p.release"
    " AND NOT (p.mergeable = 'conflict' AND p.mergeable_current AND p.mergeable_head_sha = p.head_sha) AND NOT "
    + driven_by_other(task="ct.task_id", repo="r.full_name", repo_id="p.repo_id", number="p.number")
    + " ORDER BY p.id"
)
_PULLS = {records: _PULLS_OF.replace("{source}", review_source.row(records)) for records in (False, True)}
"""The pull requests of the task (module docstring) with the reviews of the head of the source the switch
`records_decide` names (`_REVIEW`)."""
PULL_LOCK = 742181490
"""The class of the lock of one core pull request (`pg_try_advisory_xact_lock(PULL_LOCK, hashtext(hub.core_pull.id))`)
that the supervision and the guard of ADR-1517 take before either reads the other's rows of it (module docstring).
Only these two take it, and both only try it: no transaction ever waits for it."""
_MOVED = (
    "SELECT DISTINCT p.id FROM hub.core_pull_task ct JOIN hub.core_pull p ON p.repo_id = ct.repo_id"
    " AND p.number = ct.number WHERE ct.task_id = %s AND ct.role = ANY(%s) AND p.state = 'open' ORDER BY p.id"
)
"""The open pull requests whose head the task ever moved (by the index `core_pull_task_task`): every pull request
`_PULLS` can name, whatever the newest input of a person."""


def review2_of(repo: str, base: str | None, records: Sequence[Sequence[str | None]]) -> tuple[str | None, bool]:
    """The result of the Review 2 the head counts, as the coordinator counts it (`coordinator.store.reviews_of`): the
    newest record, and where the approval policy names the model of Review 2 for the base only one of that model or
    an invalid one (ADR-1153 decision 3; Review 1 of #1947 on d6c41f2: a clean Review 2 of another model, which the
    guard and auto-merge refuse, left the head finished for the supervision); None without such a record. With it
    whether the head counts none while a valid Review 2 record's model was never read (`review2_unread`, Review 1 of
    #1947 on e087fb9): the pull request is then unread (`Facts.unread`), so the supervision wakes no session on data
    the reader has not read yet. `records`: `[result, model, model_read]` of every Review 2 record of the head, the
    newest first (`_REVIEWS2`)."""
    if not records:
        return None, False
    model = texts.review2_model(repo, base)
    rows = [(2, result, 0, None, named, read == "true") for result, named, read in records]
    found = reviews_of(rows, model).get(2)
    return (None if found is None else found.result), review2_unread(rows, model)


def pull_lock(connection: Connection, pull_id: UUID) -> bool:
    """The lock of the pull request's row (`PULL_LOCK`), tried and never waited for; whether it is held now."""
    row = connection.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (PULL_LOCK, str(pull_id)))
    return bool(cast(tuple[bool], row.fetchone())[0])


def lock_pulls(connection: Connection, task_id: UUID) -> bool:
    """The locks of every open pull request whose head the task moved (`_MOVED`, module docstring), in the order of
    their rows; False as soon as another transaction holds one (the caller then decides the task on its next pass)."""
    moved = connection.execute(_MOVED, (task_id, list(HEAD_ROLES))).fetchall()
    return all(pull_lock(connection, cast(UUID, row[0])) for row in moved)


def pulls_of(
    connection: Connection, task_id: UUID, person_at: datetime, *, guard: bool = False, records: bool = False
) -> list[tuple[Any, ...]]:
    """The rows of `_PULLS` for the task since the newest input of a person, read without JIT compilation (`NO_JIT`,
    for the rest of the caller's transaction): the planner's estimate of the tests per pull request passes
    `jit_above_cost`, and compiling took 33 of the statement's 34 ms (124.7 ms at worst on a test VM) for a read of
    less than 1 ms (ADR-1191)."""
    connection.execute(NO_JIT)
    return connection.execute(_PULLS[records], (guard, task_id, list(HEAD_ROLES), person_at)).fetchall()


def read(
    connection: Connection, task_id: UUID, now: datetime, *, guard: bool = False, records: bool = False
) -> Facts | None:
    """The facts of the task (module docstring), None for an unknown task; `guard` is whether the switch
    `open_pull_guard` is on (the guard's orders count only then), `records` whether the switch `records_decide` is on
    (the reviews of the head are its review records then, its comments otherwise, `_REVIEW`)."""
    task = connection.execute(
        _TASK.format(person=person_input("t.id")), (list(RUNNING_OPERATION_STATES), task_id)
    ).fetchone()
    if task is None:
        return None
    task_open, coordinator, person_at, running = task
    session = connection.execute(_SESSION, (task_id,)).fetchone()
    session_id, state, ended = session if session is not None else (None, None, None)
    stopped, interrupted = failover.held(connection, session_id) if session_id is not None else (False, False)
    record = derive(read_inputs_all(connection, [task_id], now)[task_id].inputs)
    pulls: list[Pull] = []
    unread = False
    if person_at is not None:
        for row in pulls_of(connection, task_id, person_at, guard=guard, records=records):
            pull_id, repo, number, head, read_at, review1, reviews2, base, guarded, conflicted, handed = row
            if coordinator and not handed:
                continue  # the working mode `coordinator` runs it: neither a case nor unread (`rules.case`)
            review2, model_unread = review2_of(repo, base, reviews2)
            pull = Pull(
                cast(UUID, pull_id),
                repo,
                number,
                head,
                review1,
                review2,
                guarded=bool(guarded),
                conflicted=bool(conflicted),
                handed=bool(handed),
            )
            pulls.append(pull)
            # a Review 2 of the head whose model the reader has not read yet is not read either (`review2_of`)
            unread = unread or model_unread or (ended is not None and read_at < ended)
    return Facts(
        task_open=bool(task_open),
        coordinator=bool(coordinator),
        session_id=cast(UUID | None, session_id),
        session_state=state,
        person_at=person_at,
        turn_ended_at=ended,
        stopped=stopped,
        interrupted=interrupted,
        attention=(record.category, record.reason),
        running=bool(running),
        pulls=tuple(pulls),
        unread=unread,
    )
