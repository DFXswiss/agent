"""Jobs of the contexts area (ADR-027 section 4): `contexts.expire` removes the uploads of context checkpoints that
received no chunk for 6 hours (an upload the runner abandoned: it retries with a new object; ADR-072 section 6). A
restore never sees such an object (only complete checkpoints are read), so removing it loses nothing.

`contexts.pr_watch_untold` (ADR-608, "Bound") audits, every `UNTOLD_INTERVAL_SECONDS`, each link of an open task whose
current conflict no session of the task was told of, or that no report read, for longer than `watch.BOUND_S`, with
its reason, once per reason (`watch.untold_scan`, then each link in a transaction of its own, `watch.untold_link`):
also when no device reports any more, which no report could show; and it derives the attention record of those tasks
again (`blocked/conflict_untold`, which notifies the owner). The same pass records the conflicts outside the core
repositories whose reminders are used up or not taken (`watch.limits_due`), whose task becomes
`blocked/pulls_unfinished`, each task's in one transaction with its attention record (`_limit`). The report that reads such a conflict does both in its own transaction
(`watch._standstills`), so the pass is the safety net for a device that reports nothing.

`contexts.pr_watch_outcomes` (ADR-608, "Outcomes the watch settles"), every `UNTOLD_INTERVAL_SECONDS`, books the outcome
of a session's link from the watch's kept state - of a link a device's `github.merge_base` made, which no device reports
to `POST /v1/device/pr-outcomes`, and the merge of every other one its device has not reported yet - and books its
task completed by that route's rule (`completion.settle_watched`); before that, it stores the state the hub's reader
keeps of a closed task's link (`watch.reader_ended`: its end, or open again once reopened).

`contexts.pulls_done` (HOT-53, "Reconciliation" of `agent_hub.tasks.completion`), every `UNTOLD_INTERVAL_SECONDS`,
applies that rule again to the open tasks whose pull requests all ended and on which no agent works, so a task closes
also when no report arrives after its agent went idle (`completion.pulls_ended`). Then it closes the tasks without a
pull request, and those reopened after their last one ended, whose result is delivered (`agent_hub.tasks.delivered`,
ADR-4681). An event that may have finished a task begins the pass at once (`agent_hub.tasks.looks`).
Every step of both rules bounds its wait for a lock, and a refused one is repeated soon (`agent_hub.jobs.turns`,
ADR-4716 section 7).

`contexts.pr_outcomes_compare` (ADR-1316 P8, first slice), every `hub_outcomes.INTERVAL_SECONDS` while the switch
`pr_outcomes_compare` or `pr_outcomes_book` is on, derives the outcome of every covered link from the hub's own state
and keeps it beside the booked one (`agent_hub.tasks.hub_outcomes.sweep`); it books only while `pr_outcomes_book` is on
(second slice, `agent_hub.tasks.hub_booking`).

`contexts.link_states` (contracts/changes/PULLS-LINK-STATES.md), every `linkstates.SECONDS` and at once after
the events that wake it (`linkstates.wake`), stores the state of each linked pull request and the figures of each
workgroup's links (`agent_hub.contexts.linkstates`). `contexts.link_states_fill` works out the links
nobody looked at yet, once before the hub serves requests: it fails, and the hub does not start, while some stay
without a state."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import datetime
from functools import partial
from typing import Any
from uuid import UUID

from agent_hub.attention import store as attention
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.contexts import linkstates, watch
from agent_hub.contexts.store import expire as expire_uploads
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.jobs.turns import REFUSED, Turns, bound
from agent_hub.pulls.covered import created as created_pulls
from agent_hub.records import outside_hold
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion, delivered, hub_outcomes, looks

LOG = logging.getLogger("agent_hub.contexts")
EXPIRE_INTERVAL_SECONDS = 600.0
UNTOLD_INTERVAL_SECONDS = 60.0


def expire(context: Any) -> int:
    """One pass; the number of uploads removed (logged when there were some)."""
    with transaction(context.pool) as connection:
        removed = expire_uploads(connection, context.clock())
    if removed:
        LOG.info("contexts.expire removed=%d", removed)
    return removed


def _refresh(context: Any, task_id: Any, now: Any) -> None:
    """Derive the task's attention record again in its own transaction and send its frames after the commit."""
    effects = Effects()
    with transaction(context.pool) as connection:
        attention.refresh(connection, task_id, now, effects)
    effects.flush()


def _limit(context: Any, links: Sequence[tuple[UUID, int, str]], now: Any) -> None:
    """Record that the reminders of a task's conflicts ended (`watch.reminders_used_up`) together with the task's
    attention record, and send its frames after the commit: a hub that stops in between, or a record that cannot be
    derived, leaves neither, and the next pass finds the conflicts again. The audit lock comes before the rows, as in a
    report (`watch._lock`)."""
    effects = Effects()
    with transaction(context.pool) as connection:
        wait_audit_lock(connection)
        tasks = watch.reminders_used_up(connection, now=now, links=links)
        if tasks:
            attention.refresh_all(connection, tasks, now, effects)
    effects.flush()


def _isolated(what: str, step: Callable[[], None]) -> None:
    """Run one step of `pr_watch_untold`; a failure is logged and ends only this step (the next pass makes it up)."""
    try:
        step()
    except Exception:
        LOG.exception("contexts.pr_watch_untold %s failed", what)


def pr_watch_untold(context: Any) -> int:
    """One pass: the scan (`watch.untold_scan`), then each link it names in a transaction of its own
    (`watch.untold_link`, its `pr_watch` frame sent after that commit), so a report waits at most for one link of the
    pass (ADR-1191); the number of links audited (logged when there were some). Then the attention record of every
    task the pass names is derived again, each in its own transaction (`attention.store.refresh` takes the audit lock):
    an idle task with a link past the bound becomes `blocked/conflict_untold`, whose signal `task.attention` notifies
    its owner (`agent_hub.notifications.rules.attention_rule`), and a record whose link was told or settled meanwhile
    leaves it. The scan names these tasks from the stored state (`watch._refresh_tasks`), so a refresh that fails is
    made up by the next pass; a failure of a frame or of one task's refresh is logged and the other tasks are refreshed
    all the same."""
    now = context.clock()
    online = context.config.device_online_seconds
    with transaction(context.pool) as connection:
        scanned, tasks = watch.untold_scan(connection, now=now, online_seconds=online)
    audited = 0
    for link in scanned:
        frames = Effects()
        with transaction(context.pool) as connection:
            task_id = watch.untold_link(connection, link, now=now, online_seconds=online, effects=frames)
        if task_id is not None:
            linkstates.wake()  # the lists hold it after the next pass: begin it now, whatever the next link waits for
            audited += 1
            tasks.append(task_id)
        _isolated("frames", frames.flush)  # the `pr_watch` frame of the link audited (ADR-608)
    with transaction(context.pool) as connection:
        limits = watch.limits_due(connection, now=now)
    for task_id, links in limits.items():
        _isolated(f"limit {task_id}", partial(_limit, context, links, now))
    for task_id in dict.fromkeys(tasks):
        _isolated(f"task {task_id}", partial(_refresh, context, task_id, now))
    if audited:
        LOG.info("contexts.pr_watch_untold audited=%d", audited)
    return audited


def pr_watch_outcomes(context: Any) -> int:
    """One pass of the outcomes the watch settles (`completion.watched_outcomes`): each link in its own transaction
    (`completion.settle_watched`, which locks the row of the link, then the audit lock, then the task, like `POST
    /v1/device/pr-outcomes`); the number booked (logged when there were some). First, in a transaction of its own that
    holds only its one statement's row locks, the state the hub's reader keeps of closed tasks' links
    (`watch.reader_ended`, ADR-608 amendment of 2026-12-22); their frames are read after that commit and sent then
    (`watch.reader_frames`)."""
    now = context.clock()
    with transaction(context.pool) as connection:
        settled = watch.reader_ended(connection, now=now)
    if settled:
        linkstates.wake()  # the stored states of these links follow at once, whatever the work below waits for
        frames = Effects()
        with transaction(context.pool) as connection:
            watch.reader_frames(connection, settled, now=now, effects=frames)
        frames.flush()
        LOG.info("contexts.pr_watch_outcomes reader_ended=%d", len(settled))
    with transaction(context.pool) as connection:
        links = completion.watched_outcomes(connection)
    booked = 0
    for link in links:
        effects = Effects()
        with transaction(context.pool) as connection:
            settles = completion.settle_watched(connection, link, now, effects) is not None
        if settles:
            linkstates.wake()  # before the next link, whose task another transaction may hold
            booked += 1
        effects.flush()
        if settles:
            completion.link_ended(*link[:3])
    if booked:
        created_pulls.wake()  # where the hub cannot read the repository, the outcome ends the kept pull request
        outside_hold.wake()  # the `off` of a merged link holds nothing any more
        LOG.info("contexts.pr_watch_outcomes booked=%d", booked)
    return booked


def pulls_done(context: Any) -> int:
    """One pass of the reconciliation (`completion.pulls_ended`): the rule of `POST /v1/device/pr-outcomes` applied to
    each candidate in its own transaction (`completion.complete_if_done`, which locks the task first), then the rule of
    the delivered results (`_delivered`); the number of tasks both closed (each logged when there were some). A task
    whose close fails is logged with its ID and keeps neither the other tasks nor the second rule from their turn."""
    now = context.clock()
    completion.bind(context.config.features)  # the switch `task_todos` of this process
    with transaction(context.pool) as connection:
        tasks = completion.pulls_ended(connection, now)
    completed = 0
    with _ENDED.round() as pass_:
        for task_id in pass_.turns(tasks):
            effects = Effects()
            with pass_.step(task_id) as wait_ms:
                try:
                    with transaction(context.pool) as connection:
                        bound(connection, wait_ms)
                        verdict = completion.complete_if_done(connection, task_id, now, effects)
                except REFUSED:
                    raise  # no failure of the task: `pass_` takes it again soon
                except Exception:
                    LOG.exception("contexts.pulls_done task=%s failed", task_id)
                    continue
                effects.flush()
                completed += verdict.state == completion.COMPLETED
    if completed:
        LOG.info("contexts.pulls_done completed=%d", completed)
    return completed + _delivered(context, now)


_after: list[UUID] = [delivered.FIRST]
"""The last task `_delivered` looked at, so its next pass goes on after it: a position of this process only, never a
fact; a new process starts at the first task."""
_HOURLY = looks.Hourly(looks.CLOSES.job)
_ENDED: Turns[UUID] = Turns(looks.CLOSES.job)
"""The tasks of ended pull requests whose step another transaction's lock left over."""
_DELIVERED: Turns[UUID] = Turns(looks.CLOSES.job)
"""As `_ENDED`, of `_delivered`."""
_late: set[UUID] = set()
"""The tasks of the newest pass only the hourly look named, so one a lock left over is still logged as such."""


def _delivered(context: Any, now: datetime) -> int:
    """The tasks whose result is delivered (`agent_hub.tasks.delivered`), those an event named first
    (`agent_hub.tasks.looks`), each in its own transaction; how many it closed (logged when there were some). A task
    whose decision fails is logged with its ID, and the pass goes on. What only the hourly look finds is logged as a
    defect (`looks.Hourly`)."""
    _HOURLY.begins(now)
    with transaction(context.pool) as connection:
        found = delivered.candidates(connection, now, _after[0])
    _after[0] = list(found)[-1] if len(found) == delivered.LIMIT else delivered.FIRST
    named = dict.fromkeys(looks.CLOSES.take(delivered.LIMIT), True)
    left = {task_id: task_id not in _late for task_id in _DELIVERED.left()}
    due = {**named, **left, **found, **named}
    _late.clear()
    _late.update(task_id for task_id, moved in due.items() if not moved)
    closed = 0
    with _DELIVERED.round() as pass_:
        for task_id in pass_.turns(due):
            effects = Effects()
            with pass_.step(task_id) as wait_ms:
                try:
                    with transaction(context.pool) as connection:
                        bound(connection, wait_ms)
                        outcome = delivered.close_if_delivered(connection, task_id, now, effects)
                except REFUSED:
                    raise  # no failure of the task: `pass_` takes it again soon
                except Exception:
                    LOG.exception("contexts.pulls_done task=%s failed", task_id)
                    continue
                effects.flush()
                closed += outcome == delivered.CLOSED
                if outcome is not None and task_id in _late:
                    _HOURLY.found(task_id, outcome, now)
    if closed:
        LOG.info("contexts.pulls_done delivered=%d", closed)
    return closed


JOBS = (
    Job("contexts.expire", EXPIRE_INTERVAL_SECONDS, expire),
    Job("contexts.pr_watch_untold", UNTOLD_INTERVAL_SECONDS, pr_watch_untold),
    Job("contexts.pr_watch_outcomes", UNTOLD_INTERVAL_SECONDS, pr_watch_outcomes),
    Job(looks.CLOSES.job, UNTOLD_INTERVAL_SECONDS, pulls_done, wakeable=True),
    Job("contexts.pr_outcomes_compare", hub_outcomes.INTERVAL_SECONDS, hub_outcomes.sweep),
    Job(linkstates.JOB, linkstates.SECONDS, linkstates.LinkStates(), wakeable=True),
    Job(linkstates.FILL_JOB, linkstates.FILL_SECONDS, linkstates.fill, at_start=True),
)
