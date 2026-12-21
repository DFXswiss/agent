"""The coordinator's GitHub writes the hub makes itself (owner decision of 2026-12-21: D-1 of ADR-1316 extended from
merges to the process writes; ADR-1417 section 6, ADR-1660 section 7).

David May decided on 2026-12-21 that the hub makes the process writes of the working mode `coordinator` itself: the
review comments, the label `ci`, the closing comment and Ready. Ready is the hub's write of ADR-1932 (WP-29b,
`agent_hub.prflow.ready`); this module makes the others, with the same writer and the same credential path: the merge
executor's `merging.github_writer.AppWriter` (`merging.policy.writer`), which takes its tokens from the hub's shared
credential provider of DFX Agent's one App, here for the writer's operation `pull.write` (`pull_requests` write and
`metadata` read: a comment, a label - no `contents`, so it never moves a ref). It writes only what a job of the state
machine produced (`machine.State.writes`), only on the pull request of a task with the mode, never code, never a push,
never a deletion (E-66); `merge_base` and the resolution of a conflict stay with the session, because they write code.

- `writes_for(org)`: whether the hub can write for the organization now, from memory only - the hand-over of ADR-1660
  is on and the shared provider gives a writer's token for the organization (`policy.hands_over`,
  `policy.hand_over_orgs`, as `agent_hub.operations.readying.writes_for` of ADR-1932 decides Ready) - and the writer in
  use can make these writes (`ready_writer`). The machine reads it as `Facts.hub_writes`: only then are the label and
  the closing comment the hub's writes; without it the jobs are those of ADR-1417.
- `record_review`: the seam of the hub's review runs (T2, the hub starts the review subagents). The reviewer's text and
  verdict are sealed for the hub (`agent_hub.operations.reviews`: the hub never sees the parameters) and the hub keeps
  no text (E-67), so a review comment the hub posts is the record of a run without any defect built from facts
  (`texts.review_record`): T2 calls `record_review` with the run, the head, the reviewer's session, its passes, its
  model fields and the auto-merge class it confirmed, once the reviewer reported a complete pass of both lanes without
  a defect and with nothing set aside. It records the write only while the task's current job is that review run of
  exactly that head, the session is a subagent of the task whose recorded model is the model number (KONZEPT E-80),
  and the pull request's author is DFX Agent's App - the A38 guard counts only the author's review comments, so a
  comment of the hub on another author's pull request would count for nothing and the session posts it as before.
- `run_pass` (the job `coordinator.writes`, every `INTERVAL_SECONDS`): for each task with the mode whose state holds a
  write not claimed yet, at most `LIMIT` a pass, each write at most once, as `prflow.live` carries out its writes:
  1. in a transaction on the mode's row (`store.ROW`, `FOR UPDATE SKIP LOCKED`), the write is revalidated against the
     reader's row of the pull request: open at exactly the write's head, the label only on a draft without `ci`; a
     write that no longer applies is ended `stale`; while the hub cannot write for the organization it stays for the
     next pass. Its text is built (`texts.hub_closing_comment`, `texts.review_record`; a record the hub's own copy of
     the guard's parser does not read as a clean review of the run and head is ended `refused:record_invalid`), and the
     write is claimed (`claimed_at`);
  2. outside every transaction the writer writes it (ADR-1191 section 3);
  3. a second transaction records the outcome on the write: `done`, `refused:<code>`, `unclear:<code>` or `failed`.
  A claimed write is never written again, whatever its outcome; the history of the mode's row keeps every state.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.automerge.conditions import CLASSES
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import identity
from agent_hub.jobs import Job
from agent_hub.merging import policy
from agent_hub.merging.github_writer import WriterError
from agent_hub.modes import store as modes
from agent_hub.pulls import a38_reviews
from agent_hub.sessions.taskstate import TaskRow

from . import machine, store, texts

LOG = logging.getLogger("agent_hub.coordinator")
INTERVAL_SECONDS = 10.0
LIMIT = 50
CI = "ci"
ORIGIN = "coordinator"
_OPEN = (
    "SELECT tm.task_id FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id WHERE tm.mode = %s"
    " AND tm.state = 'on' AND t.state <> 'closed' AND tm.driver_state -> 'writes' @> %s ORDER BY tm.task_id LIMIT %s"
)
"""The tasks with the mode whose state holds a write not claimed yet (module docstring, `run_pass`)."""
_SESSION = "SELECT model_id FROM hub.session WHERE id = %s AND task_id = %s AND depth > 0"
"""The recorded model of a subagent session of the task (KONZEPT E-80)."""
_FIELD = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/@+()-]{0,63}")
"""The form of a model field the record names (provider, label, model number)."""
REFUSALS = (
    "not_coordinated",
    "not_current",
    "not_clean",
    "not_reviewer",
    "not_app_author",
    "hub_writer_unavailable",
    "recorded",
)
"""Why `record_review` records nothing (its answer), in the order checked."""
Connection = psycopg.Connection[Any]


def ready_writer(writer: object) -> bool:
    """The writer in use can make the coordinator's writes (`comment` and `label`) and is available now."""
    if not (callable(getattr(writer, "comment", None)) and callable(getattr(writer, "label", None))):
        return False
    return bool(cast(Any, writer).available())


def writes_for(org: UUID) -> bool:
    """The hub can write for `org` now (module docstring), from memory only."""
    if not policy.hands_over() or not ready_writer(policy.writer()):
        return False
    found = policy.hand_over_orgs()
    return found is None or str(org).lower() in found


def app_author() -> str:
    """The login of DFX Agent's App as GitHub names the author of its pull requests (`<slug>[bot]`)."""
    return f"{identity.load().slug}[bot]"


def _pull(connection: Connection, task_id: UUID, state: machine.State) -> tuple[Any, ...] | None:
    """The reader's row of the task's pull request as the machine reads it (`store._PULL`), when it is the state's:
    its state, head, draft, labels, base and author; None otherwise."""
    row = connection.execute(store._PULL, (task_id,)).fetchone()
    if row is None or (row[1], row[2]) != (state.repo, state.number):
        return None
    return (row[3], row[4], row[5], row[6], row[23], row[12])


def record_review(  # noqa: PLR0911 - one answer per check, in the order of `REFUSALS`
    connection: Connection,
    task_id: UUID,
    *,
    run: int,
    head: str,
    session_id: UUID,
    passes: int,
    model: tuple[str, str, str],
    confirmed: str | None,
    now: datetime,
) -> str | None:
    """Record the hub's review comment of run `run` for `head` (module docstring, `record_review`) in the caller's
    transaction; None when recorded, else the reason (`REFUSALS`). `model` is the provider, the label and the model
    number of the reviewer's session; `confirmed` the auto-merge class the reviewer confirmed (`CLASSES`), or None."""
    row = connection.execute(store.ROW.replace(" SKIP LOCKED", ""), (task_id, store.MODE)).fetchone()
    if row is None:
        return "not_coordinated"
    state, task = machine.State.of(row[0]), TaskRow(*row[1:])
    order, kind = state.order, machine.REVIEW_1 if run == 1 else machine.REVIEW_2
    if run not in (1, 2) or state.head != head or order is None or order.kind != kind or order.head != head:
        return "not_current"
    if passes < 1 or (confirmed is not None and confirmed not in CLASSES):
        return "not_clean"
    if not all(isinstance(field, str) and _FIELD.fullmatch(field) for field in model):
        return "not_clean"
    session = connection.execute(_SESSION, (session_id, task_id)).fetchone()
    if session is None or session[0] != model[2]:
        return "not_reviewer"
    pull = _pull(connection, task_id, state)
    if pull is None or str(pull[5] or "").lower() != app_author():
        return "not_app_author"
    if not writes_for(task.org_id):
        return "hub_writer_unavailable"
    if state.write_of(machine.REVIEW_COMMENT, run) is not None:
        return "recorded"
    found = machine.Write(
        id=UUID(uuid7()),
        kind=machine.REVIEW_COMMENT,
        head=head,
        at=store.in_ms(now),
        run=run,
        session_id=session_id,
        passes=passes,
        model=model,
        confirmed=confirmed,
    )
    after = replace(state, writes=(*state.writes, found))
    modes.keep_hub_driver(connection, task, store.MODE, after.json(store.in_ms(now)), now=now, audited=False)
    return None


def _checked(state: machine.State, write: machine.Write, pull: tuple[Any, ...] | None) -> bool:
    """The write still applies (module docstring, `run_pass` step 1): the pull request is open at exactly its head,
    which is the head of the state; the label only on a draft without `ci`."""
    if pull is None or pull[0] != "open" or pull[1] != write.head or state.head != write.head:
        return False
    if write.kind == machine.LABEL_CI:
        labels = tuple(pull[3] or ())
        return bool(pull[2]) and not any(str(label).strip().lower() == CI for label in labels)
    return True


def _text(write: machine.Write, repo: str, number: int, base: str | None) -> str | None:
    """The text of a comment write, None for one the hub's copy of the guard's parser does not read as a clean
    review of the run and head (module docstring, `run_pass` step 1); the label has none."""
    if write.kind == machine.CLOSING_COMMENT:
        return texts.hub_closing_comment(write, repo, number)
    if write.kind != machine.REVIEW_COMMENT:
        return ""
    body = texts.review_record(write, repo, number, base)
    read = a38_reviews.read_comment(body)
    if read is None or (read.run, read.head, read.result) != (write.run, write.head, machine.NO_DEFECT):
        return None
    return body


def _ended(state: machine.State, write_id: UUID, now: datetime, outcome: str | None) -> machine.State:
    """The state with the write `write_id` claimed at `now` and, when given, its outcome."""
    writes = tuple(
        replace(found, claimed_at=found.claimed_at or now, outcome=outcome or found.outcome)
        if found.id == write_id
        else found
        for found in state.writes
    )
    return replace(state, writes=writes)


Claimed = tuple[machine.Write, policy.Pinned, str]


def _claim(connection: Connection, task_id: UUID, now: datetime) -> Claimed | str | None:
    """Step 1 for the task's first open write: the claimed write with its target and text, the outcome of a write
    ended at once (`stale`, `refused:record_invalid`), or None when nothing is to do now (the row is held, no open
    write, or the hub cannot write for the organization)."""
    row = connection.execute(store.ROW, (task_id, store.MODE)).fetchone()
    if row is None:
        return None
    state, task = machine.State.of(row[0]), TaskRow(*row[1:])
    write = next((found for found in state.writes if found.open), None)
    if write is None or not writes_for(task.org_id):
        return None
    pull = _pull(connection, task_id, state)
    text = _text(write, cast(str, state.repo), cast(int, state.number), None if pull is None else pull[4])
    outcome = "stale" if not _checked(state, write, pull) else "refused:record_invalid" if text is None else None
    after = _ended(state, write.id, now, outcome)
    modes.keep_hub_driver(connection, task, store.MODE, after.json(now), now=now, audited=False)
    if outcome is not None:
        return outcome
    target = policy.Pinned(
        id=str(write.id),
        repo=cast(str, state.repo),
        number=cast(int, state.number),
        base=str(cast(tuple[Any, ...], pull)[4]),
        head_sha=write.head,
        policy_version=None,
        attempts=0,
        origin=ORIGIN,
        person=False,
        org=str(task.org_id),
    )
    return write, target, cast(str, text)


def _written(writer: Any, write: machine.Write, target: policy.Pinned, text: str) -> str:
    """Step 2, outside every transaction: the outcome of the write."""
    try:
        written = writer.label(target, CI) if write.kind == machine.LABEL_CI else writer.comment(target, text)
    except WriterError as error:
        return _code("refused", error.code)
    except Exception:  # an error the writer did not name is recorded as `failed` and never stops the pass
        LOG.exception("coordinator.writes write=%s failed", write.id)
        return "failed"
    if written.outcome in ("posted", "labelled"):
        return "done"
    return _code("unclear" if written.outcome == "unclear" else "refused", written.code or written.outcome)


def _code(kind: str, code: str) -> str:
    return f"{kind}:" + (re.sub(r"[^a-z0-9_]", "_", code.lower())[:40] or "unknown")


def _record(connection: Connection, task_id: UUID, write_id: UUID, outcome: str, now: datetime) -> None:
    """Step 3: the outcome on the write, when the state still holds it (a new head dropped it)."""
    row = connection.execute(store.ROW.replace(" SKIP LOCKED", ""), (task_id, store.MODE)).fetchone()
    if row is None:
        return
    state, task = machine.State.of(row[0]), TaskRow(*row[1:])
    if not any(found.id == write_id for found in state.writes):
        return
    after = _ended(state, write_id, now, outcome)
    modes.keep_hub_driver(connection, task, store.MODE, after.json(now), now=now, audited=False)


def _one(pool: Any, task_id: UUID, now: datetime, writer: Any) -> str | None:
    """Steps 1 to 3 for the task's first open write; the name it is counted by, None when nothing was done."""
    try:
        with transaction(pool) as connection:
            claimed = _claim(connection, task_id, now)
        if not isinstance(claimed, tuple):
            return claimed
        write, target, text = claimed
        outcome = _written(writer, write, target, text)
        with transaction(pool) as connection:
            _record(connection, task_id, write.id, outcome, now)
    except Exception:  # one task's failure is logged and never stops the others; a claim is never written again
        LOG.exception("coordinator.writes task=%s failed", task_id)
        return "error"
    LOG.info("coordinator.writes task=%s kind=%s head=%s outcome=%s", task_id, write.kind, write.head[:12], outcome)
    return outcome


def run_pass(pool: Any, now: datetime, writer: Any) -> dict[str, int]:
    """One pass (module docstring); the count of each outcome. Nothing while the writer cannot make these writes."""
    if not ready_writer(writer):
        return {}
    now = store.in_ms(now)
    with transaction(pool) as connection:
        rows = connection.execute(_OPEN, (store.MODE, Jsonb([{"claimed_at": None}]), LIMIT)).fetchall()
    counted: dict[str, int] = {}
    for row in rows:
        name = _one(pool, cast(UUID, row[0]), now, writer)
        if name is not None:
            counted[name] = counted.get(name, 0) + 1
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass with the merge executor's writer in use (module docstring)."""
    return run_pass(context.pool, context.clock(), policy.writer())


JOBS = (Job("coordinator.writes", INTERVAL_SECONDS, sweep),)
