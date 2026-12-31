"""The job of the early-stop check (pull request #2194): `earlystop.decide`, every `DECIDE_INTERVAL_SECONDS` while the
switch `work_through` is on, decides at most `DECIDE_LIMIT` undecided cases, oldest first after the last case of the
pass before (`store.undecided` with the cursor `_after`, as `movedtarget.decide` goes on), each in a transaction of its
own (`store.decide`), so it holds nothing a request needs longer than one decision (ADR-1191 section 3). A continuation
it orders is told to the session's device after the commit (the hint `notice_now`, ADR-1316 P4). A final decision
derives the task's attention record in its transaction and has the task looked at at once for its close
(`agent_hub.tasks.looks`, ADR-4681). A case whose decision fails is logged with its ID and rolled back; the pass goes on
with the next one, and a later pass takes it again. A
case whose session's lock another decision holds (`store.Decided.locked`, ADR-2194 point 17) is neither decided nor
failed and not counted: the job notes it (`_noted`, at most `NOTED_MAX`), and the next pass decides the noted cases
that are still undecided first, whatever their age, before the cases of its scan (`store.noted`, ADR-2194 point 18).
Every pass logs its decisions per event or reason (`earlystop.decide ordered=1 limit=1 ...`); the audit
`session.early_stop` keeps each one. Off, the job reads nothing and writes nothing, and its note stays as it was.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.attention import store as attention
from agent_hub.db.pool import transaction
from agent_hub.features import WORK_THROUGH
from agent_hub.jobs import Job
from agent_hub.movedtarget import jobs as moved_jobs
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import looks

from . import store

LOG = logging.getLogger("agent_hub.earlystop")
DECIDE_INTERVAL_SECONDS = moved_jobs.DECIDE_INTERVAL_SECONDS
"""The interval of the moved-target check's decisions: the same job, a hub job that decides the cases of a guest's
reports of turn ends (REVIEW.md, "Behavior that differs does not make a different job")."""
DECIDE_LIMIT = moved_jobs.DECIDE_LIMIT
"""The cases one pass decides at most, the moved-target check's bound of the same job."""
NOTED_MAX = DECIDE_LIMIT // 4
"""The skipped cases the job notes at most (`_noted`): a quarter of a pass, so the noted cases a pass decides first
leave at least three quarters of `DECIDE_LIMIT` to its scan. A case skipped while the note is full is not noted; a later
scan inside `store.SCAN_WINDOW` decides it, as before the note (ADR-2194 point 18)."""
_after: list[tuple[datetime, UUID]] = [store.FIRST]
"""The last case of the pass before: the next pass goes on after it. A position of this process only, never a fact: a
new process starts at the first case."""
_noted: dict[UUID, None] = {}
"""The cases a pass skipped because another decision of their session held its lock, in the order they were skipped:
the next pass reads them by their IDs first (`store.noted`). A note of this process only: a restart of the hub loses
it, and such a case is then found again only by the scan, inside its window."""


def _cases(context: Any, now: datetime) -> list[store.Case]:
    """The cases of one pass: the noted ones still undecided, then the scan's (`_after`) up to `DECIDE_LIMIT` in all,
    without a noted case the scan returns again. The note is emptied; `_decide` notes again what is skipped again."""
    with transaction(context.pool) as connection:
        noted = store.noted(connection, list(_noted))
        room = DECIDE_LIMIT - len(noted)
        scanned: list[store.Case] = []
        if room > 0:
            scanned, _after[0] = store.undecided(connection, now, room, _after[0])
    _noted.clear()
    tried = {case.id for case in noted}
    return noted + [case for case in scanned if case.id not in tried]


def _decide(context: Any, case: store.Case, now: datetime, counted: dict[str, int]) -> None:
    """One case in a transaction of its own (module docstring), counted into `counted` unless it failed or was
    skipped; a skipped case is noted while the note has room."""
    effects = Effects()
    try:
        with transaction(context.pool) as connection:
            decided = store.decide(connection, case, now)
            if decided.event == store.FINAL:  # what the record says of this turn's end changes with the decision
                attention.refresh(connection, case.task_id, now, effects)
    except Exception:  # one case's failure never stops the others
        LOG.exception("earlystop.decide case=%s failed", case.id)
        return
    if decided.locked:  # another decision holds the session's lock: still undecided, the next pass takes it first
        if len(_noted) < NOTED_MAX:
            _noted[case.id] = None
        return
    if decided.event == store.ORDERED and decided.device is not None:
        effects.hint(decided.device, NOTICE_HINT, {})
    effects.flush()
    if decided.event == store.FINAL:
        looks.CLOSES.add([case.task_id])
    key = decided.event if decided.event == store.ORDERED else (decided.reason or "none")
    counted[key] = counted.get(key, 0) + 1


def decide_pass(context: Any) -> dict[str, int]:
    """One pass (module docstring); the number of decisions per event or reason."""
    switches = context.config.features
    if switches is None or not switches.enabled(WORK_THROUGH):
        return {}
    now = context.clock()
    counted: dict[str, int] = {}
    for case in _cases(context, now):
        _decide(context, case, now, counted)
    if counted:
        LOG.info("earlystop.decide %s", " ".join(f"{key}={count}" for key, count in sorted(counted.items())))
    return counted


JOBS = (Job("earlystop.decide", DECIDE_INTERVAL_SECONDS, decide_pass),)
