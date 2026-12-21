"""The facts and the driver state of the working mode `coordinator` (ADR-1417 section 2).

- `candidates`: the tasks with the mode on that are not closed, in turn by their IDs.
- `facts`: what the hub holds of the task's pull request - ADR-1137's central state (`hub.core_pull`, `hub.core_repo`,
  `hub.core_review`, `hub.core_pull_task`) - and of its newest main session (`hub.session`). The task's pull request is
  the highest number among the pull requests it opened (`created`) or names in its title; a task without one, or one
  whose pull request the hub does not keep (a repository its reader does not list), has no facts. While the switch
  `coordinator_review_carry` is on and the hub's reader reads the public repository (no judgement comes otherwise), the
  facts name the runs an older clean review could carry over to the head (`carry.candidates`), and always whether the
  light checks have a run on the head (ADR-1468). While the switch `coordinator_review1_scope` is on and the reader
  reads the repository, they name whether an earlier head has a clean Review 1, so the hub can scope Review 1 of the
  head (ADR-1476; also in a private repository). While the switch `coordinator_base_merge` is on, a conflicting head
  also has the files both sides changed from its fresh facts (`basemerge.taken`, ADR-1469), or is pending until they
  are built.
- `step`: one decision of one task in the caller's transaction: the mode's row of `hub.task_mode` is taken
  `FOR UPDATE SKIP LOCKED` (a row another transaction holds is decided by the next pass, nothing waits), the machine
  decides (`machine.decide`), a changed state is written to `driver_state` and a new step is audited
  `task.mode_driver {mode, step}` by the hub, last in the transaction - both through the record's own writer
  (`agent_hub.modes.store.keep_hub_driver`). The hub deletes nothing (E-66): the row's history keeps every earlier
  state (`hub.keep_row`). While the hub keeps no pull request of the task, the state names why (`start_reason_of`,
  auto-merge's reasons of a link without facts, with `read_failed` and `read_throttled` GitHub's error and the account's
  quota, E-88), and a new reason or code is audited `task.mode_driver {mode, step, reason, read_*?}`, so a task that
  stays in `start` says why (second live test of the mode, 2026-12-21); a changed time or count alone is no new row.
- `delivered`: the device's outcome `delivered` of a job (`agent_hub.notices.coordinator`).
- The triage of ADR-1467 (`checks_of`, `triage_of`): while the switch `coordinator_check_triage` is on
  (`src/agent_hub/features.json`), the checks of the head leave out the failures of an older head on it, and the runs
  the hub may re-run once reach the machine (`Facts.rerun`); off, the facts are read as before.
- The light checks on push of ADR-1478 (`light_of`): while the switch `coordinator_light_on_push` is on, the light
  workflows of the repository and the head branch reach the machine (`Facts.light`, `Facts.branch`).

A person's `on` clears the driver state (`agent_hub.modes.store.switch_on`), so the machine starts over; `off` keeps it
and the machine no longer runs.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.autofix import store as autofix
from agent_hub.automerge import hubfacts, reads
from agent_hub.crypto.ids import uuid7
from agent_hub.features import (
    COORDINATOR_CHECK_TRIAGE,
    COORDINATOR_LIGHT_ON_PUSH,
    COORDINATOR_REVIEW1_SCOPE,
    COORDINATOR_REVIEW_CARRY,
    Switches,
)
from agent_hub.modes import store as modes
from agent_hub.sessions.taskstate import TaskRow

from . import basemerge, light, machine, texts

Connection = psycopg.Connection[Any]
MODE = "coordinator"
TURN_ENDED = ("idle", "suspended")
"""The states of the task's newest main session in which its turn has ended."""
ROW = (
    "SELECT tm.driver_state, t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason FROM hub.task_mode tm"
    " JOIN hub.task t ON t.id = tm.task_id WHERE tm.task_id = %s AND tm.mode = %s AND tm.state = 'on'"
    " AND t.state <> 'closed' FOR UPDATE OF tm SKIP LOCKED"
)
"""The mode's row of a task with its task, taken for one decision (module docstring, `step`); also the carry-over's
write (`agent_hub.coordinator.carry.keep`)."""
_PULL = (
    "SELECT p.id, r.full_name, p.number, p.state, p.head_sha, p.draft, p.labels, coalesce(r.private, true),"
    " p.mergeable,"
    " coalesce(p.mergeable IS NOT NULL AND p.mergeable_head_sha = p.head_sha AND p.mergeable_current, false),"
    " p.repo_id, coalesce(f.checks_read, false), p.author,"
    # the inputs of auto-merge's own test whether its facts may be decided on (`hubfacts.fresh`)
    " f.head_sha, f.facts, f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader, r.read_error,"
    " r.read_failure, p.head, p.base FROM hub.core_pull_task ct"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE ct.task_id = %s AND (ct.role = 'created' OR ct.source = 'title') AND r.full_name IS NOT NULL"
    " AND r.unlisted_at IS NULL AND r.coordinated ORDER BY p.number DESC, p.read_at DESC LIMIT 1"
)


def checks_of(found: dict[str, Any] | None, triage: bool = False) -> str:
    """The checks of the head as auto-merge judges them (`hub.core_pull_facts`, ADR-1316 P5), `found` the facts only
    while auto-merge itself may decide on them (`hubfacts.fresh` and read checks; else None), never the raw rollup of
    `hub.core_pull.ci`: `failure` only when a check of the head is red (`red_checks`, the A38 verdicts left out),
    `success` only when every check ran and passed (`checks`) and the light checks of the trusted lifecycle have a run
    (`light_missing` false); everything else - pending checks, missing, stale or unread facts - is `pending`.
    With `triage` (the switch `coordinator_check_triage`, ADR-1467) `red_checks` and `checks` are those of the fact
    `triage`, which leaves out the failures of an older head on this head, where the build wrote it; a red head whose
    re-run waits for a workflow run still going (`going`) is `pending`."""
    if found is None:
        return "pending"
    judged = found.get("triage") if triage else None
    if isinstance(judged, dict):
        # a red run that waits for its workflow run to end before its re-run is no red head yet (`going`, ADR-1467)
        red, state = judged.get("red") is True and judged.get("going") is not True, judged.get("checks")
    else:
        red, state = found.get("red_checks") is True, found.get("checks")
    if red is True:
        return "failure"
    if state == "success" and found.get("light_missing") is False:
        return "success"
    return "pending"


def light_of(built: dict[str, Any] | None, repo: str, switches: Switches | None) -> tuple[str, ...]:
    """The light workflows the session starts on push (ADR-1478): those of the repository (`light.workflows_of`) while
    the switch `coordinator_light_on_push` is on and the hub's last build of the pull request's facts, of any head,
    says it is no fork's (`fork` false: the head repository does not change with the head); none without a build. The
    hub's check H4c admits the dispatch only for a task in the mode and an own branch, whatever this says."""
    if switches is None or not switches.enabled(COORDINATOR_LIGHT_ON_PUSH):
        return ()
    if built is None or built.get("fork") is not False:
        return ()
    return light.workflows_of(repo)


def triage_of(found: dict[str, Any] | None, triage: bool) -> tuple[machine.Runs, int]:
    """The runs the hub may re-run once and the number of failures of an older head it left out (ADR-1467): the fact
    `triage` of the usable facts with the switch on, else none."""
    judged = found.get("triage") if found is not None and triage else None
    if not isinstance(judged, dict):
        return (), 0
    return machine.runs_of(judged.get("rerun")), int(judged.get("stale") or 0)


_REVIEWS = (
    "SELECT run, result, comment_id, at, model, model_read FROM hub.core_review WHERE repo_id = %s AND number = %s"
    " AND head_sha = %s ORDER BY run, at DESC, comment_id DESC"
)
"""Every A38 review comment of the head, the newest of each run first (`reviews_of`, `review2_unread`)."""


def reviews_of(rows: list[tuple[Any, ...]], model: str | None) -> dict[int, machine.Review]:
    """The review of each run the head counts (`_REVIEWS` rows, the newest of each run first): the newest comment of the
    run; for Review 2, where the approval policy names its model for the base (`model`, `texts.review2_model`,
    ADR-1882), only while that newest one is invalid or names the model - a newest valid Review 2 of another model (or
    of lanes that name none alike) leaves the head without a Review 2, never an older one in its place, as the guard
    and auto-merge choose it (ADR-1153 decision 3, `automerge.rules.review._counted`). So the machine orders Review 2
    again with the model its job names (second live test of 2026-12-21: an Opus Review 2 moved the machine on where
    develop requires `claude-fable-5-2`)."""
    found: dict[int, machine.Review] = {}
    seen: set[int] = set()
    for run, result, comment_id, at, named, *_read in rows:
        if run in seen:
            continue
        seen.add(run)
        if run == 2 and model is not None and result != machine.INVALID and named != model:
            continue  # the newest Review 2 names another model: none counts
        found[run] = machine.Review(result=result, comment_id=comment_id, at=at)
    return found


def review2_unread(rows: list[tuple[Any, ...]], model: str | None) -> bool:
    """The newest Review 2 row of the head is valid and was written before its model was read
    (`hub.core_review.model_read` false, migration `20261221172108_core_review_model`), while the policy names a model:
    whether it counts (`reviews_of`) is unknown until the reader reads the pull request once more
    (`agent_hub.pulls.reader`), so the machine holds the decision instead of ordering Review 2 on data not read yet
    (`machine.Facts.review2_unread`; Review 1 of #1947 on e087fb9)."""
    newest = next((row for row in rows if row[0] == 2), None)
    return model is not None and newest is not None and newest[1] != machine.INVALID and not newest[5]


_SESSION = (
    "SELECT state, device_id FROM hub.session WHERE task_id = %s AND depth = 0"
    " ORDER BY created_at DESC, id DESC LIMIT 1"
)


@dataclass(frozen=True)
class Stepped:
    """One decision: the new step, and the device to tell of a new job (None: no new job, or no session runs)."""

    step: str
    device: UUID | None


_CANDIDATES = (
    "SELECT tm.task_id FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id WHERE tm.mode = %s"
    " AND tm.state = 'on' AND t.state <> 'closed' AND tm.task_id > %s ORDER BY tm.task_id LIMIT %s"
)
FIRST = UUID(int=0)


def candidates(connection: Connection, limit: int, after: UUID = FIRST) -> list[UUID]:
    """At most `limit` tasks with the mode on that are not closed, in the order of their IDs from the one after `after`
    on, going round to the first ones when fewer follow: a pass that names the last task of the pass before as `after`
    takes every task in turn, whether its state changed or not, so none starves (`jobs.sweep`)."""
    rows = connection.execute(_CANDIDATES, (MODE, after, limit)).fetchall()
    found = [cast(UUID, row[0]) for row in rows]
    if len(found) < limit and after != FIRST:
        more = connection.execute(_CANDIDATES, (MODE, FIRST, limit - len(found))).fetchall()
        found += [cast(UUID, row[0]) for row in more if row[0] not in found]
    return found


def facts(
    connection: Connection, task_id: UUID, switches: Switches | None, now: datetime
) -> tuple[machine.Facts, UUID | None] | None:
    """The facts of the task's pull request and the device of its newest main session (module docstring)."""
    pull = connection.execute(_PULL, (task_id,)).fetchone()
    if pull is None:
        return None
    pull_id, repo, number, state, head, draft, labels, private, mergeable, current, repo_id, read, author = pull[:13]
    usable = read and hubfacts.fresh((head, *pull[13:22]), now)  # p.head and p.base follow (ADR-1478)
    built = cast(dict[str, Any] | None, pull[14])
    kept = built if usable else None
    triage = switches is not None and switches.enabled(COORDINATOR_CHECK_TRIAGE)
    ci = checks_of(kept, triage)
    rerun, stale = triage_of(kept, triage)
    light_workflows = light_of(built, repo, switches)
    rows = connection.execute(_REVIEWS, (repo_id, number, head)).fetchall()
    # the policy is read only for a head with a Review 2 comment: most decisions have none yet
    model = texts.review2_model(repo, str(pull[23])) if any(row[0] == 2 for row in rows) else None
    reviews = reviews_of(rows, model)
    unread = review2_unread(rows, model)
    carry_on = switches is not None and switches.enabled(COORDINATOR_REVIEW_CARRY)
    scope_on = switches is not None and switches.enabled(COORDINATOR_REVIEW1_SCOPE)
    reads = pull[19] == "ok" and pull[20] is None  # the reader reads the repository: a judgement can come
    found_runs: frozenset[int] = frozenset()
    if reads and ((carry_on and not private) or scope_on):
        from . import carry  # noqa: PLC0415 - the carry-over reads this module

        found_runs = frozenset(carry.candidates(connection, repo_id, number, head, author))
    # a private repository carries nothing (its suite needs a comment of the head); a later Review 1 is scoped there too
    carriable = found_runs if carry_on and not private else frozenset()
    session, device = connection.execute(_SESSION, (task_id,)).fetchone() or (None, None)
    merge = mergeable if current else "unknown"  # ADR-1137 keeps the last answer
    prepared = merge == "conflict" and basemerge.enabled(switches)  # ADR-1469: the files of both sides
    found = machine.Facts(
        repo=repo,
        number=number,
        open=state == "open",
        head=head,
        draft=draft,
        labels=tuple(labels),
        private=private,
        mergeable=merge,
        ci=ci,
        review1=reviews.get(1),
        review2=reviews.get(2),
        turn_ended=session in TURN_ENDED,
        fixer=merge == "conflict" and autofix.in_effect(connection, switches, pull_id),
        carriable=carriable,
        carry_on=carry_on,
        # the light checks have a run on the head, whatever the freshness of the facts' other values (ADR-1468)
        light_ran=pull[13] == head and built is not None and built.get("light_missing") is False,
        scopable=scope_on and 1 in found_runs,
        scope_on=scope_on,
        overlap=basemerge.taken(kept) if prepared and kept is not None else None,
        overlap_pending=prepared and not usable,
        rerun=rerun,
        stale=stale,
        light=light_workflows,
        branch=str(pull[22]),
        base=str(pull[23]),
        review2_unread=unread,
    )
    return found, device


_WHY = (
    "SELECT r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL, r.reader, r.reader_reset_at,"
    " r.reconcile_seconds, r.read_error, r.read_failure, r.read_failure_status, r.read_failure_words,"
    " r.read_failure_at, r.read_failure_remaining, r.read_failure_reset_at, p.id IS NOT NULL, f.failure"
    " FROM hub.core_pull_task ct JOIN hub.core_repo r ON r.id = ct.repo_id"
    " LEFT JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = ct.repo_id AND f.number = ct.number"
    " WHERE ct.task_id = %s AND (ct.role = 'created' OR ct.source = 'title')"
    " ORDER BY 1 DESC, ct.number DESC LIMIT 1"
)
"""What the hub keeps of the task's pull request when `_PULL` finds none (`start_reason_of`): a listed one first."""


FAILED_READS = ("read_failed", "read_throttled")
"""The reasons whose failed read the state and the audit keep (`State.start_code`, `State.start_read`): GitHub's error
and the account's quota, never a silent wait (E-88)."""
_READ = (("status", "read_status"), ("at", "read_at"), ("remaining", "read_remaining"), ("reset_at", "read_reset_at"))
"""`reads.reason_of`'s detail by auto-merge's audit names (`contracts/audit/pr.auto_merge.json`); GitHub's free-text
message stays with the link's state, as in auto-merge's audit."""


def start_reason_of(connection: Connection, task_id: UUID) -> machine.Why:
    """Why the hub keeps no pull request of the task (`State.start_reason`): auto-merge's reason of a link without facts
    (`agent_hub.automerge.reads.reason_of`) - `not_tied` without a pull request the hub tied to the task, `not_core` for
    one in a repository the hub does not coordinate, `read_failed` (`not_configured`, ...) or `read_throttled` while the
    reader cannot read it, `not_read_yet` before it read it - and for `read_failed` and `read_throttled` the failed read
    from the hub's own records (code, status, time, remaining points, reset time; only those the hub holds)."""
    row = connection.execute(_WHY, (task_id,)).fetchone()
    reason, detail = reads.reason_of(reads.NOT_TIED if row is None else reads.Read(True, *row))
    if reason not in FAILED_READS:
        return reason, None, ()
    code = detail.get("code")
    read = tuple(sorted((name, detail[key]) for key, name in _READ if detail.get(key) is not None))
    return reason, None if code is None else str(code), read


def in_ms(now: datetime) -> datetime:
    """The time as the driver state keeps it (milliseconds, `format_time`)."""
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def step(connection: Connection, task_id: UUID, now: datetime, switches: Switches | None) -> Stepped | None:
    """One decision of the task (module docstring); None when nothing changed or another transaction holds the row."""
    row = connection.execute(ROW, (task_id, MODE)).fetchone()
    if row is None:
        return None
    now = in_ms(now)
    before = machine.State.of(row[0])
    read = facts(connection, task_id, switches, now)
    why = start_reason_of(connection, task_id) if read is None else machine.NO_WHY
    after = machine.decide(None if read is None else read[0], before, now, lambda: UUID(uuid7()), why)
    if after == before:
        return None
    task = TaskRow(*row[1:])
    # audited once per new reason or code: a moving time or count of the same failed read is kept, never audited again
    new_reason = (after.start_reason, after.start_code) != (before.start_reason, before.start_code)
    audited = after.step != before.step or (after.start_reason is not None and new_reason)
    reason: dict[str, str | int] = {"reason": after.start_reason} if after.start_reason is not None else {}
    if after.start_code is not None:  # a code of a closed list of the database, as auto-merge's `read_code`
        reason["read_code"] = after.start_code
    reason.update(after.start_read)
    modes.keep_hub_driver(connection, task, MODE, after.json(now), now=now, audited=audited, why=reason)
    told = after.order is not None and after.order != before.order
    return Stepped(after.step, read[1] if read is not None and told else None)


def delivered(
    connection: Connection, task_id: UUID, order_id: UUID, session_id: UUID, now: datetime, *, device: UUID
) -> bool:
    """The job `order_id` of the task reached the session: its `delivered_at` is set once and audited by the device
    (`task.mode_driver` with the current step); whether it changed (False: the mode is off, the job is no longer the
    task's current one, or it was delivered before)."""
    row = connection.execute(ROW.replace(" SKIP LOCKED", ""), (task_id, MODE)).fetchone()
    if row is None:
        return False
    state = machine.State.of(row[0])
    order = state.order
    if order is None or order.id != order_id or order.delivered_at is not None:
        return False
    order = replace(order, delivered_at=in_ms(now), session_id=session_id)
    task = TaskRow(*row[1:])
    stored = {**row[0], "order": order.json()}
    modes.keep_hub_driver(connection, task, MODE, stored, now=now, audited=True, device=device)
    return True
