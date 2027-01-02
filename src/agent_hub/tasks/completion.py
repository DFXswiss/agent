"""Tasks the system books as completed (HOT-53; 03-api.md sections 4.6 and 6.1, 02-data-model.md section 2.4).

The owner on 2026-12-01: "dann muss es auch im system so gebucht und angezeigt werden" - 31 of 72 tasks without an agent
were long done (their pull request merged or closed) and stayed open until a person closed each one.

**Outcomes** (`POST /v1/device/pr-outcomes` `{items: [{session_id, epoch, tag, outcome, at}]}`, `device:session`, 1 to
`MAX_ITEMS` items): the device that registered a pull request of a task (`hub.pr_link` with `session_id`,
`agent_hub.contexts.store.link_pr`) tells the hub what became of it - `merged` or `closed` at GitHub's time `at`, or
`open` again (a closed pull request reopened). Repository and number stay on the device; the hub stores only the
outcome, GitHub's time and its own time (`outcome_seen_at`) with the link. An item whose session is unknown, did not
run on the calling device or lies in a workgroup the device does not serve, or whose link is unknown, a person's or
another session's, answers `found: false` and changes nothing; so does one whose link became another session's while the
report waited for its locks (`_displaced`, contracts/changes/PR-LINK-CREATOR.md). A device named in a valid central
certificate (rule E-62, ADR-538 section 4, step P1; `agent_hub.central.store`) may also report for a session that ran
on a platform device - never on a device of an organization (D-538-1) - in a workgroup it serves (the workgroup checked
as for the own sessions), since the outcome reads move to the central executor. The same outcome again changes nothing;
a change is audited `pr.outcome {epoch, outcome}` (actor the device, target the link). A task whose outcome changed and
that this request does not complete gets its `task` frame (`contexts.store.mark_frames`): the row carries the number of
the task's links without an outcome (`pr_open`, contracts/changes/PR-LINKS.md), and a pull request closed without a
merge can bring the "no PR" mark back (contracts/changes/DRAFT-PR.md).

**Outcomes the watch settles** (`watched_outcomes`, `settle_watched`; ADR-608, amendment of 2026-12-12, point 6): a
link a device made from its session's `github.merge_base` (`agent_hub.contexts.watch.HUB_OUTCOME`) is reported by no
device here - a device reports only the links of its own `github.create_pull_request`. The job
`contexts.pr_watch_outcomes` books its outcome from the conflict watch's kept state instead (`merged` or `closed` at the
hub's time of the read, `open` again for a later `clean` or `conflict` read of a link it booked `closed`), audited
`pr.outcome {epoch, outcome}` with the hub as actor, and applies the rule below to its task. An outcome recorded at or
after the watch's read wins over that read.
The job books the watch's `merged` of every other link of a session as well, while no device reported it yet (the
owner on 2026-12-16: "es sollte nicht notwendig sein dass du die tasks manuell schliessen musst"): the watch follows
the task's newest main session to whatever device runs it and reads every few minutes, while the device that opened
the pull request reads it only every `agent_runner.contexts.outcomes.RECHECK`, never while the task's agent works, and
not at all once it is gone. A merged link of that kind keeps its task open until its device reported the review facts
at the merged head (`reviews`, ADR-1153; the hub keeps the first, unread row of its facts), and it is no fix of an
obligation before (`obligations._FIX`): its `outcome_at` is the hub's time of the read until the device brings
GitHub's. The watch's `closed` of such a link is not booked: a booked link leaves the watch and its device reports only
pull requests that ended, so a pull request reopened after the read would stay `closed`.

**Reconciliation** (`pulls_ended`, the job `contexts.pulls_done`): the rule is applied when an outcome arrives; a task
on which an agent still worked then (an agent the merge notice woke) was left `agent` until the device's next report,
which never came when that device was gone. Every minute the job applies the rule again to each open task whose pull
requests all ended, on which no session runs or starts and nothing waits (`agent_hub.tasks.pending`; an undelivered
prompt is read under the task's lock), whose attention record is the overview's "No agent", which
nobody reopened since its last outcome arrived, that has no open obligation of a merge and no merge that waits for its
review facts - each in its own transaction, at most `RECONCILE_MAX` per pass. It complements `attention.recheck`
(`pending_reports`), which re-checks only the tasks whose agent reported them done (`agent_done`).
A device that reports the outcome the hub booked from the watch brings GitHub's time of it (`_record`).
The same pass then closes the tasks this rule never books although their result is delivered: a task without a pull
request, and one reopened after its last one ended (`agent_hub.tasks.delivered`, ADR-4681).

**The rule** (`complete_if_done`, and `complete_all` for every task of the request after its items, under the task
locks, with the work every task needs done once for all of them - ADR-1191): the system books a task as completed when

1. it is not closed (`closed` otherwise);
2. it opened at least one pull request (a link with a session) and every one of them is `merged` or `closed`
   (`pulls_open` otherwise);
3. no agent works on it: its attention record is `done` or `blocked` - the overview's "No agent"
   (`agent_hub.attention.derive.OVERVIEW`), but no wait that ends by itself (`QUIET_WAITS` there) -, or a
   question recorded before ADR-2911, no session of it is in a running state (`RUNNING`) and no instruction waits
   for a subagent of it (ADR-4686); and nothing of it waits (`waits_sent`, ADR-4681 section 6): no prompt waits for its
   delivery, no operation is under way, no session waits for the model provider or for quota, and no device of a live
   session is silent; nor is an early stop of it unsettled, of its last turn or an earlier one (`EARLY`, ADR-4681
   section 7), nor did its last turn leave a result its agent has not read (`UNREAD`, section 2), nor may the close
   lose files or an open terminal's text (`pending.unsaved_sql`, section 8); `agent` otherwise. A task whose refused
   turn nothing continues (`needs_decision/model_refused`) waits for a person and is not booked either;
4. nobody reopened it since its last outcome arrived: a task reopened (a transition out of `closed`, by a prompt or its
   status) at or after the newest `outcome_seen_at` stays open until a pull request ends again (`reopened`).

Then it is closed like `POST /v1/tasks/{task}/close` - every live session stops, `completed_by` is `system`
(`agent_hub.sessions.taskstate.completed_by` for the actor `hub`) - and audited `task.close {by: "system", reason:
"pulls_done", pulls, epoch, tag, outcome, at}`: the number of its pull requests and the link of the last one that
ended (the newest GitHub time) - the web client opens its sealed body to name it. A prompt
afterwards reopens it as every closed task (`agent_hub.tasks.service.add_prompt`).

**Closes beyond the request's share** (ADR-1191 section 4, accept and return; violation V9 of
`docs/platform/hub-call-inventory.md`): a report closes at most `CLOSE_IN_REQUEST` of the tasks the rule books, the
first by task ID. Every other one is answered `open` with `waiting` `completing`: its outcomes, obligations, facts and
audit rows are stored and committed with the report like every other item, and the job `contexts.pulls_done` closes
it from those rows within its next pass (`pulls_ended` names exactly the tasks the rule books, and `complete_if_done`
decides again under the task's lock), with the same rows, frames, stops and `task.close` audit row. A device's next
report of such a task answers `closed`; whatever changes in between (a prompt, a reopen) decides as it would before a
report. The close of a task is most of a completing page's writes, so a page of `MAX_ITEMS` items of 50 tasks no longer
writes 50 closes in one request.

**The agent's own report** (`agent_done`, stage 2; ADR-387 section 3): a main session books its own task as done with
the operation `task.complete {result}` - one sentence of result, sealed in `operation.params` like every parameter.
The hub books it at the end of that turn, when the task becomes `idle` (`agent_hub.sessions.taskstate.refresh_task`),
never in the middle of it (closing stops every live session, also the one still writing its answer). It books when

1. the task is `idle`, its newest `task.complete` of a main session was accepted (`accepted`, `executing` or
   `succeeded`) after the newest prompt and nothing of it waits (`waits_sent`), no undelivered prompt above all -
   somebody who wrote into the task, during the turn or after it, is answered first;
2. no pull request the task opened is open, and none it created lacks its link (an open pull
   request keeps it open - its record names what the pull request lacks, attention rule 6 - and the rule above
   books it when the last one ended);
3. its attention record is `done/idle` or a reason of `agent_hub.attention.derive.UNPROVEN` (the report itself
   says that the work is done), or shows a question or an approval recorded before ADR-2911 was amended by #3282
   (`BOOKED_FROM`), or it is `blocked/ended_early` and the report was requested after the turn that stopped early
   (`_books_from`, ADR-4681 section 7): it names the end of the work that stop left open; and no session runs or
   starts. No session waits for a person: neither such a question nor an open step it recorded holds a booking.

A report that waits (a link) is checked again by `attention.recheck` every minute
(`pending_reports`, `recheck_reports`), so the task is booked once the wait ends, without another prompt. Only the end
transition of the reporting turn itself books without the proof of the reporting session; the earlier main sessions of
the task need theirs then too (`pending.earlier_unsaved_sql`), since the agent names the end of its own work only.
Every later booking needs the device's report that the close loses nothing (`pending.unsaved_sql`, ADR-4681 section 8),
whatever refreshed the task: that job, a suspension of the resting session, the end of an operation or of a subagent.

Then it is closed like `POST /v1/tasks/{task}/close` with the requesting session as actor (`completed_by` `agent`) and
audited `task.close {by: "agent", reason: "agent_done", operation}`.

**Obligations** (ADR-1153, `agent_hub.tasks.obligations`): a merge never waives Review 2 or its fixes. An item
`merged` carries the review facts at the merged head (`reviews {review1, review2}`); a merged link whose reviews were
not complete and clean opens an obligation, whoever merged it, and a later pull request of the task that merged is the
fix it waits for. The facts are `unread` until the device read them where the hub's answer asked for them
(`read_reviews`), and `none` for a base without A38 reviews. A task with an open obligation, or with a merged link
whose facts were never read (`obligations.waits_for_facts`) - by its device, nor by the hub, whose own clean reviews of
a core pull request at the merged head end the wait as well (ADR-4681) -, is not booked by the rule above (step 2 holds,
then `obligation` or `reviews`) nor by its agent's report (`agent_done`). An item may name the obligation whose
instruction the device handed to the task's session (`instructed`). A merged item of a core repository (ADR-1137)
names its pull request in the clear (`pull {repo, number}`), so the link and the obligation the hub opened from its
own state of that pull request are one.

**Open to-dos** (docs/platform/pull-request-records.md, "The to-do list of a task"; only while the switch `task_todos`
is on, `bind`): the second condition of a finished task - no to-do of it is open. The rule does not book a task whose
kept count `hub.task.open_todos` is above zero (`waiting` `todos_open`, one statement for every candidate of the call
on the primary key, never counting rows), `pulls_ended` names no such task, and `agent_done` does not book it either;
`task.complete` itself is refused while one is open (`agent_hub.records.operations.held`). Off, every task finishes as
before.

The answer is `{items: [{epoch, tag, found, task?, obligation?, read_reviews?}], core_repos?}` in the order asked;
`task` (only for `found`) is `{task_id, state}` with `state` `completed` (booked by this request), `closed` (already
closed) or `open` with `waiting` (the rule's step that did not hold: `pulls_open`, `obligation`, `reviews`,
`todos_open`, `agent` or `reopened`; or `completing`: the rule holds and the job closes it, "Closes beyond the
request's share"); `obligation` (only for a link that has one) is `{id, state, instruct, session_id?}`
(`obligations.answer`: `session_id` names the session the device hands the instruction to); `read_reviews` (only for
a merged item that carried `reviews`) asks the device to read the link's review facts for its next report
(`obligations.facts_rank`, at most `obligations.FACTS_PER_ANSWER` per answer, the links never read first, then the
re-reads); `core_repos` (only when there are some) lists the core repositories of every organization of the device
and of the found items, whose pull requests the device names with `pull`; each answer names the whole list, also for
a page of a report without an item of an organization. The device asks again for a task that stays open: the
evaluation repeats at no cost of GitHub.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import signals
from agent_hub.agents import review2_fallback
from agent_hub.attention import store as attention_store
from agent_hub.attention.derive import ENDED_EARLY, NEEDS_DECISION, QUIET_WAITS, RESTING, RESULT_UNREAD
from agent_hub.audit.agents import MAIN_AGENT
from agent_hub.audit.chain import AuditRow, append_audit, append_audits
from agent_hub.audit.recorder import unchanged
from agent_hub.central import store as central
from agent_hub.contexts import same
from agent_hub.contexts.store import mark_frame, mark_frames
from agent_hub.contexts.watch import HUB_OUTCOME
from agent_hub.crypto.encoding import format_time
from agent_hub.device.access import DeviceView
from agent_hub.features import TASK_TODOS, Switches
from agent_hub.github.identities import is_member
from agent_hub.sessions import prompts, rows
from agent_hub.sessions.derive import CLOSED, INSTRUCT
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import (
    HUB,
    LINKS_SIGNAL,
    Actor,
    TaskRow,
    audit,
    audit_row,
    close_task,
    close_tasks,
    lock_task,
    lock_tasks,
    lock_tasks_sent,
    read_task,
)
from agent_hub.tasks import obligations
from agent_hub.tasks.pending import (
    REPORT,
    earlier_unsaved_sql,
    ended_early_sql,
    stopped_at_sql,
    unread_sql,
    unsaved_sql,
    waits_sql,
)

Connection = psycopg.Connection[Any]
MAX_ITEMS = 50
OUTCOMES = ("merged", "closed", "open")
FINAL_OUTCOMES = ("merged", "closed")
OUTCOME_AUDIT = "pr.outcome"
REASON = "pulls_done"
NO_AGENT = ("done", "blocked")
"""Attention categories in which no agent works and nobody is asked (the overview's "No agent")."""
RUNNING = (
    "requested",
    "vm_assigning",
    "vm_ready",
    "sandbox_ready",
    "agent_starting",
    "prompt_delivering",
    "working",
    "resuming",
)
"""Session states in which an agent runs or starts."""
COMPLETED, ALREADY_CLOSED, OPEN = "completed", "closed", "open"
COMPLETE_TYPE = REPORT
"""The operation with which a main session books its own task as done (`agent_done`)."""
AGENT_REASON = "agent_done"
REPORTED = ("accepted", "executing", "succeeded")
"""States of a `task.complete` the hub accepted and that was not refused afterwards."""
IDLE = "idle"
BOOKED_FROM = frozenset({*(RESTING - {ENDED_EARLY}), (NEEDS_DECISION, "question"), (NEEDS_DECISION, "approval")})
"""The attention records the agent's own report closes a task from, whenever it was made (`agent_done` step 3); from
`ENDED_EARLY` only a report made after the stopped turn does (`_books_from`)."""
PULLS_OPEN, AGENT, REOPENED = "pulls_open", "agent", "reopened"
"""The steps of the rule that did not hold (`waiting`); `obligations.holds` names `obligation` and `reviews`."""
TODOS_OPEN = "todos_open"
"""`waiting` of a task the rule would book while a to-do of it is open (the switch `task_todos`, module docstring)."""
COMPLETING = "completing"
"""`waiting` of a task the rule books but whose close a report leaves to the job `contexts.pulls_done` (module
docstring, "Closes beyond the request's share")."""
CLOSE_IN_REQUEST = 5
"""The tasks one report closes itself at most (`complete_all`, `close_at_most`; ADR-1191 section 4): the close of a
task - its row, its sessions' stops, their transitions, frames, signals and audit rows - is most of a completing page's
writes, so a page of 50 tasks closes the first five by task ID and leaves the others to the job."""


@dataclass(frozen=True)
class Item:
    """One checked item of the request body."""

    session_id: str
    epoch: int
    tag: str
    outcome: str
    at: datetime
    reviews: obligations.Facts | None = None
    """The review facts at the merged head (`merged` only; module docstring, "Obligations")."""
    instructed: UUID | None = None
    """The obligation whose instruction the device handed to the task's session."""
    pull: tuple[str, int] | None = None
    """A pull request of a core repository in the clear (`owner/name`, number; `merged` only; module docstring,
    "Obligations")."""


@dataclass(frozen=True)
class Verdict:
    """The rule's answer for one task (module docstring)."""

    state: str
    waiting: str | None = None

    def json(self, task_id: UUID) -> dict[str, Any]:
        found: dict[str, Any] = {"task_id": str(task_id), "state": self.state}
        if self.waiting is not None:
            found["waiting"] = self.waiting
        return found


_LINKS = (
    "SELECT k.n, s.org_id, s.wg_id, s.device_id, l.task_id,"
    " (SELECT t.state FROM hub.task t WHERE t.id = l.task_id) = 'closed', l.outcome, l.outcome_at,"
    " (SELECT true FROM hub.pr_link_outcome_booking b WHERE b.wg_id = l.wg_id AND b.epoch = l.epoch AND b.tag = l.tag)"
    " IS NOT NULL AND ((SELECT c.covered FROM hub.pr_link_outcome_compare c"
    " WHERE c.wg_id = l.wg_id AND c.epoch = l.epoch AND c.tag = l.tag) IS NOT FALSE OR l.outcome = 'merged'),"
    " (SELECT d.kind = 'platform' FROM hub.device d WHERE d.id = s.device_id),"
    " (SELECT f.seq = 1 AND f.review1 IS NULL FROM hub.merge_review f WHERE f.wg_id = l.wg_id AND f.epoch = l.epoch"
    " AND f.tag = l.tag ORDER BY f.seq DESC LIMIT 1)"
    " FROM unnest(%b::uuid[], %b::int[], %b::text[])"
    " WITH ORDINALITY AS k(session_id, epoch, tag, n) JOIN hub.session s ON s.id = k.session_id"
    " LEFT JOIN hub.pr_link l ON l.wg_id = s.wg_id AND l.epoch = k.epoch AND l.tag = k.tag AND l.session_id = s.id"
)
"""The session of each item with the task of its link (none without one), in one statement for the whole page; with
what `_quiet` decides by, read without a lock in the same statement, so that decision costs no wait of its own: whether
the link's task is closed, the link's kept outcome and its time, and whether the hub holds the link's outcome (the
expression of `_HELD`); whether the session ran on a platform device; and whether the newest row of the link's review
facts is still the first one without words, so that a merge a device reports now is kept as such
(`obligations.confirmed`). The task, the booking, the comparison, the device and the facts are scalar subqueries by
their primary keys, one index probe per item each: a scalar subquery is never hashed or pulled up into a join, so no
plan reads a whole table for them. As joins of the page they let the first report of a hub take 257.7 ms for a page of
50 tasks at production's volume, with one wait of 160.1 ms on this statement (`test_merge_obligations_timing`,
ADR-1191)."""
Quiet = tuple[bool, str | None, datetime | None, bool, bool]
"""What `_LINKS` read of an item's link without a lock (`_quiet`): its task is closed, its kept outcome and that
outcome's time, whether the hub holds the outcome (`_HELD`), and whether a report of its merge is still to be kept
(`obligations.confirmed`)."""


def _links(
    connection: Connection, view: DeviceView, device: UUID, items: Sequence[Item], *, root_key: bytes | None
) -> tuple[list[tuple[UUID, UUID, UUID] | None], dict[int, Quiet]]:
    """`(org, workgroup, task)` of each item's link when the calling device may report it (module docstring), read for
    all items at once (`_LINKS`, ADR-1191): a session of the calling device in a workgroup it reads, or, for a central
    executor, a session of a platform device in a workgroup it serves. Whether the caller is one is asked once, and only
    for a page with such a session (`root_key`: none for a caller that does not judge central certificates). And by the
    item's index what `_LINKS` read of its link for `_quiet` (none for a link of a central executor, which `_quiet`
    never counts quiet)."""
    arrays = ([item.session_id for item in items], [item.epoch for item in items], [item.tag for item in items])
    rows = {int(row[0]) - 1: row for row in connection.execute(_LINKS, arrays).fetchall() if view.reads_wg(row[2])}
    central_rows = any(row[3] != device and row[9] for row in rows.values())
    executor = central_rows and root_key is not None and central.is_executor(connection, device, root_key)
    scopes: list[tuple[UUID, UUID, UUID] | None] = []
    facts: dict[int, Quiet] = {}
    for index in range(len(items)):
        row = rows.get(index)
        served = row is not None and (row[3] == device or (executor and row[9]))
        scopes.append((row[1], row[2], row[4]) if row is not None and served and row[4] is not None else None)
        if row is not None and row[3] == device and row[4] is not None:
            facts[index] = (bool(row[5]), row[6], row[7], bool(row[8]), bool(row[10]))
    return scopes, facts


def _store(connection: Connection, link: tuple[UUID, int, str], outcome: str, at: datetime, now: datetime) -> bool:
    """Store an outcome on the link `(wg, epoch, tag)` (its task is locked): `merged` or `closed` at `at`, or `open`
    (none); True when it changed."""
    wg_id, epoch, tag = link
    final = outcome in FINAL_OUTCOMES
    changed = connection.execute(
        "UPDATE hub.pr_link SET outcome = %s, outcome_at = %s, outcome_seen_at = %s"
        " WHERE wg_id = %s AND epoch = %s AND tag = %s AND outcome IS DISTINCT FROM %s RETURNING tag",
        (
            outcome if final else None,
            at if final else None,
            now if final else None,
            wg_id,
            epoch,
            tag,
            outcome if final else None,
        ),
    ).fetchone()
    return changed is not None


_OUTCOMES = (
    "SELECT l.wg_id, l.epoch, l.tag, l.outcome, l.outcome_at, l.outcome_seen_at FROM hub.pr_link l"
    " JOIN unnest(%b::uuid[], %b::int[], %b::text[]) AS k(wg_id, epoch, tag)"
    " ON l.wg_id = k.wg_id AND l.epoch = k.epoch AND l.tag = k.tag"
)
_STORE_ALL = (
    "WITH locked AS (SELECT l.wg_id, l.epoch, l.tag FROM hub.pr_link l"
    " JOIN unnest(%b::uuid[], %b::int[], %b::text[]) AS k(wg_id, epoch, tag)"
    " ON l.wg_id = k.wg_id AND l.epoch = k.epoch AND l.tag = k.tag"
    ' ORDER BY l.wg_id, l.epoch, l.tag COLLATE "C" FOR NO KEY UPDATE OF l)'
    " UPDATE hub.pr_link l SET outcome = k.outcome, outcome_at = k.at, outcome_seen_at = k.seen"
    " FROM unnest(%b::uuid[], %b::int[], %b::text[], %b::text[], %b::timestamptz[], %b::timestamptz[])"
    " AS k(wg_id, epoch, tag, outcome, at, seen), locked WHERE l.wg_id = k.wg_id AND l.epoch = k.epoch"
    " AND l.tag = k.tag AND locked.wg_id = l.wg_id AND locked.epoch = l.epoch AND locked.tag = l.tag"
)
"""The outcomes of a page in one statement. The report holds the rows of its links since before the audit lock
(`agent_hub.contexts.same.hold_rows`), so this waits for nobody; `locked` takes them in the same key order with the same
strength. `FOR NO KEY UPDATE`, the lock the update itself takes: the report holds the audit lock by now, and `POST
/v1/device/pr-watch` waits for that lock while it holds the links `FOR KEY SHARE` (`agent_hub.contexts.watch._lock`),
so `FOR UPDATE` here would deadlock with it."""


KeptOutcomes = dict[tuple[UUID, int, str], tuple[str | None, datetime | None, datetime | None]]
"""The kept outcome of each link `(wg, epoch, tag)`: `(outcome, outcome_at, outcome_seen_at)` (`_OUTCOMES`)."""
_HELD = (
    "SELECT l.wg_id, l.epoch, l.tag, l.outcome, l.outcome_at, l.outcome_seen_at,"
    " b.tag IS NOT NULL AND (c.covered IS NOT FALSE OR l.outcome = 'merged') FROM hub.pr_link l"
    " JOIN unnest(%b::uuid[], %b::int[], %b::text[]) AS k(wg_id, epoch, tag)"
    " ON l.wg_id = k.wg_id AND l.epoch = k.epoch AND l.tag = k.tag"
    " LEFT JOIN hub.pr_link_outcome_booking b ON b.wg_id = l.wg_id AND b.epoch = l.epoch AND b.tag = l.tag"
    " LEFT JOIN hub.pr_link_outcome_compare c ON c.wg_id = l.wg_id AND c.epoch = l.epoch AND c.tag = l.tag"
)
"""`_OUTCOMES` with whether the hub holds the link's outcome from its own state (`agent_hub.tasks.hub_booking`), in the
same statement, so the switch adds no wait: the primary keys of the booking and of the link's comparison per link. The
hub holds a link it has booked while the comparison's pass, which books, has not written that the link left coverage
(`hub.pr_link_outcome_compare.covered` false, `agent_hub.tasks.hub_outcomes`, "Leaving coverage"), and always a merge
it booked (a merge is final). A booked link that left coverage takes the device's report again, as before the
booking: the hub books nothing for it any more, so its end would otherwise never be booked."""
_REPORT_DAY = (
    "INSERT INTO hub.pr_link_outcome_report_day (day, kind, items)"
    " SELECT %s::date, k.kind, k.items FROM unnest(%b::text[], %b::bigint[]) AS k(kind, items)"
    " ON CONFLICT (day, kind) DO UPDATE SET items = hub.pr_link_outcome_report_day.items + EXCLUDED.items"
)
"""The day's counts of the device's items for links the hub has booked (`agent_hub.tasks.hub_booking`); only adds."""
AGREES, DIFFERS = "agrees", "differs"
"""The kinds of `hub.pr_link_outcome_report_day`: the device's item has the hub's outcome at the same second, or not."""


def _outcomes_sent(
    connection: Connection, found: Sequence[tuple[Item, tuple[UUID, UUID, UUID]]], *, booking: bool = False
) -> Callable[[], tuple[KeptOutcomes, set[tuple[UUID, int, str]]]]:
    """The kept outcomes of the links of `found` (`_OUTCOMES`) and, while the hub books outcomes (`booking`, the switch
    `pr_outcomes_book`), the links whose outcome it holds (`_HELD`, the same read with one more column; none without
    it), its statement sent now and read by the returned function: in the pipeline of a report it goes out with the
    lock of the tasks and the other reads under it, one wait for all of them (`_report`, ADR-1191)."""
    keys = [(scope[1], item.epoch, item.tag) for item, scope in found]
    arrays = ([key[0] for key in keys], [key[1] for key in keys], [key[2] for key in keys])
    sent = connection.execute(_HELD if booking else _OUTCOMES, arrays)

    def read() -> tuple[KeptOutcomes, set[tuple[UUID, int, str]]]:
        kept: KeptOutcomes = {}
        booked: set[tuple[UUID, int, str]] = set()
        for row in sent.fetchall():
            key = (row[0], int(row[1]), str(row[2]))
            kept[key] = (row[3], row[4], row[5])
            if booking and row[6]:
                booked.add(key)
        return kept, booked

    return read


def _quiet(
    items: Sequence[Item],
    scopes: Sequence[tuple[UUID, UUID, UUID] | None],
    facts: Mapping[int, Quiet],
    *,
    booking: bool,
) -> set[UUID]:
    """The tasks of a report that it answers without a lock (`_report`): closed, and every item of them changes nothing
    - its link keeps the same outcome at the same time (`_record`), it carries no review facts and no instruction, it
    names no core pull request of a merge (`_oblige`), it is no merge whose report the hub has still to keep
    (`obligations.confirmed`), and the hub does not count it for the day (`booked`, a write).
    Such a task is `closed` in the answer (`ALREADY_CLOSED`), as `complete_all` answers it, and nothing of it is
    written, so it takes neither its row nor the global audit lock (Review 1 of #2562, ADR-1191). Decided from what the
    page's first statement read without a lock (`_LINKS`, `facts`), so it costs no wait; a task closed or reopened
    meanwhile is decided by the device's next report, as if this one had come a moment earlier. An open task is never
    quiet: the report refreshes and may close it."""
    closed: set[UUID] = set()
    loud: set[UUID] = set()
    for index, (item, scope) in enumerate(zip(items, scopes, strict=True)):
        if scope is None:
            continue
        fact = facts.get(index)
        final = item.outcome in FINAL_OUTCOMES
        if (
            fact is None
            or (booking and fact[3])
            or item.reviews is not None
            or item.instructed is not None
            or (item.outcome == "merged" and (item.pull is not None or fact[4]))
            or fact[1] != (item.outcome if final else None)
            or (final and fact[2] != item.at)
        ):
            loud.add(scope[2])
        elif fact[0]:
            closed.add(scope[2])
    return closed - loud


def _agrees(item: Item, kept: tuple[str | None, datetime | None, datetime | None]) -> bool:
    """The device's item has the outcome the hub booked (`kept`), a final one at the same second of GitHub's time."""
    outcome = item.outcome if item.outcome in FINAL_OUTCOMES else None
    if outcome != kept[0]:
        return False
    return outcome is None or (kept[1] is not None and int(item.at.timestamp()) == int(kept[1].timestamp()))


def _record(
    connection: Connection,
    device: UUID,
    found: Sequence[tuple[Item, tuple[UUID, UUID, UUID]]],
    now: datetime,
    current: KeptOutcomes,
    *,
    booked: set[tuple[UUID, int, str]] | None = None,
) -> list[AuditRow]:
    """Store the outcome of each item on its link, in the order given, as `_store` stores one after the other (their
    tasks are locked): the audit row of each change (module docstring). At most three statements for the whole page
    (ADR-1191): the kept outcomes are read once (`current`, read by the caller with `_outcomes_sent` under the tasks'
    locks), each item changes its link when its outcome differs from the one before it, the last change of each
    link is written in one statement, and the day's counts of the items of booked links in one more.
    The same final outcome at another time - the hub booked it from the watch at its own time of the read
    (`settle_watched`) - takes GitHub's time of the item, unaudited (the outcome did not change) and keeping the time
    the hub first saw it (`outcome_seen_at`).
    A link whose outcome the hub holds from its own state (`booked`, `_HELD`, `agent_hub.tasks.hub_booking`) keeps the
    hub's outcome: the item is not written but counted for the day as `agrees` or `differs` (`_REPORT_DAY`, one
    statement), so a device that disagrees is counted, never silently taken. A booked link that left the hub's coverage
    takes the item as before, except over a booked merge."""
    keys = [(scope[1], item.epoch, item.tag) for item, scope in found]
    current = dict(current)
    written: KeptOutcomes = {}
    audited = []
    counts = {AGREES: 0, DIFFERS: 0}
    for (item, scope), key in zip(found, keys, strict=True):
        final = item.outcome in FINAL_OUTCOMES
        outcome = item.outcome if final else None
        if booked and key in booked:
            counts[AGREES if _agrees(item, current[key]) else DIFFERS] += 1
            continue
        kept, at, seen = current[key]  # every found item's link exists (`_links`)
        if kept == outcome:
            if final and at != item.at:  # GitHub's time replaces the hub's time of the watch's read
                current[key] = written[key] = (outcome, item.at, seen)
            continue
        current[key] = written[key] = (outcome, item.at if final else None, now if final else None)
        audited.append(_audited(device, item, scope, now))
    if written:
        rows = [(*key, *values) for key, values in written.items()]
        columns = [[row[index] for row in rows] for index in range(6)]
        connection.execute(_STORE_ALL, (*columns[:3], *columns))
    counted = [(kind, items) for kind, items in counts.items() if items]
    if counted:
        day = now.astimezone(UTC).date()
        connection.execute(_REPORT_DAY, (day, [kind for kind, _ in counted], [items for _, items in counted]))
    return audited


def _audited(device: UUID, item: Item, scope: tuple[UUID, UUID, UUID], now: datetime) -> AuditRow:
    """The audit row of a changed outcome (module docstring)."""
    org_id, wg_id, task_id = scope
    return AuditRow(
        at=now,
        actor_kind="device",
        actor_id=device,
        action=OUTCOME_AUDIT,
        result="ok",
        org_id=org_id,
        wg_id=wg_id,
        task_id=task_id,
        session_id=UUID(item.session_id),
        device_id=device,
        target_kind="pr_link",
        target_id=item.tag,
        detail={"epoch": item.epoch, "outcome": item.outcome},
    )


_REOPENED = (
    "SELECT task_id, max(at) FROM (SELECT task_id, seq, state, at, lag(seq) OVER w AS before_seq,"
    " lag(state) OVER w AS before_state FROM hub.task_transition WHERE task_id = ANY(%b::uuid[])"
    " WINDOW w AS (PARTITION BY task_id ORDER BY seq)) AS t"
    " WHERE before_state = 'closed' AND before_seq = seq - 1 AND state <> 'closed' GROUP BY task_id"
)
"""The newest time each task left `closed` (a prompt or its status reopened it), in one query for all of them; a
task that never did is left out. A transition left `closed` when the one before it (`seq - 1`) was `closed`; both are
read from the transitions of these tasks alone, in the order of the key (ADR-1191: a join of the table with itself let
the planner scan every task's `closed` transitions)."""
_NOT_ASKED = "reason IN ('question', 'approval', 'model_refused')"
"""The attention records no answer of a person is needed for to finish the task: a question or an approval recorded
before ADR-2911, and a turn the model provider refused (ADR-4581), whose pull requests may end all the same."""
_WAITING_SQL = "('pending', 'unknown')"
"""The task states of a task that goes on by itself or whose device does not answer (`agent_hub.sessions.derive`)."""
_QUIET = ", ".join(f"'{reason}'" for _category, reason in sorted(QUIET_WAITS))
_NOT_AWAITED = f"reason NOT IN ({_QUIET})"
"""The record is no wait that ends by itself (`attention.derive.QUIET_WAITS`): the agent is being woken for the end of a
step (ADR-4685) or a continuation of a refused turn is due (ADR-4686); a wait for GitHub's quota is a state of the task
(`_WAITING_SQL`). A wait is no end (KONZEPT E-106), and the task goes on by itself, so it is not closed meanwhile (the
rule's step 3)."""
_CALM = (
    "SELECT task_id FROM hub.task_attention WHERE task_id = ANY(%b::uuid[])"
    f" AND ((category = ANY(%s) AND {_NOT_AWAITED}) OR {_NOT_ASKED})"
    f" AND NOT EXISTS (SELECT 1 FROM hub.task w WHERE w.id = task_id AND w.state IN {_WAITING_SQL})"
)
"""The tasks whose attention record is one of the overview's \"No agent\" or no question (`_busy_all`), and of which
no part waits: a task that goes on by itself is never finished (ADR-4759); not one whose agent is being woken."""
_INSTRUCTED = (
    "(SELECT true FROM hub.operation o WHERE o.task_id = {task} AND o.state IN ('accepted', 'executing')"
    f" AND o.type = '{INSTRUCT}' AND EXISTS (SELECT 1 FROM hub.session r WHERE r.id = o.session_id"
    " AND r.state NOT IN ('stopped', 'failed')) ORDER BY o.created_at DESC, o.id DESC LIMIT 1) IS NOT NULL"
)
"""An instruction to a subagent of the task is not handed over yet: while the subagent waits for the model provider it
is no work (`agent_hub.sessions.derive.instruction_waits_sql`), but the task is not finished either (ADR-4686). One row
of the partial index `operation_task_running`."""
_RUNNING = (
    "SELECT k.id FROM unnest(%b::uuid[]) AS k(id) WHERE EXISTS (SELECT 1 FROM hub.session s"
    f" WHERE s.task_id = k.id AND s.state = ANY(%s)) OR {_INSTRUCTED.format(task='k.id')}"
)
"""The tasks with a session in a running state or an instruction that waits (`_busy_all`)."""
_PULLS = (
    "SELECT task_id, epoch, tag, outcome, outcome_at, outcome_seen_at FROM hub.pr_link"
    " WHERE task_id = ANY(%b::uuid[]) AND session_id IS NOT NULL"
    ' ORDER BY task_id, created_at, epoch, tag COLLATE "C"'
)
"""The pull requests the tasks opened, oldest first per task (`_pulls_all`)."""


def _reopened(found: Sequence[tuple[Any, ...]]) -> dict[UUID, datetime]:
    """The rows of `_REOPENED` by task."""
    return {cast(UUID, row[0]): cast(datetime, row[1]) for row in found}


def _busy(connection: Connection, task: TaskRow) -> bool:
    """An agent works on the task or somebody is asked (the rule's step 3; `_busy_all` of the one task)."""
    return task.id in _busy_all(connection, [task.id])


def _busy_all(connection: Connection, task_ids: Sequence[UUID]) -> set[UUID]:
    """The tasks of `task_ids` an agent works on or where somebody is asked (the rule's step 3): no attention record of
    the overview's "No agent", or a session in a running state - two queries for all of them."""
    ids = list(task_ids)
    calm = {cast(UUID, row[0]) for row in connection.execute(_CALM, (ids, list(NO_AGENT))).fetchall()}
    running = {cast(UUID, row[0]) for row in connection.execute(_RUNNING, (ids, list(RUNNING))).fetchall()}
    return _busy_of(ids, calm, running)


def _busy_of(task_ids: Sequence[UUID], calm: set[UUID], running: set[UUID]) -> set[UUID]:
    """The tasks of `task_ids` an agent works on or where somebody is asked, from the tasks of `_CALM` and
    `_RUNNING`."""
    return {task_id for task_id in task_ids if task_id not in calm or task_id in running}


def _pulls(connection: Connection, task_id: UUID) -> list[tuple[Any, ...]]:
    """The pull requests the task opened: `(epoch, tag, outcome, outcome_at, outcome_seen_at)` oldest first
    (`_pulls_all` of the one task)."""
    return _pulls_all(connection, [task_id])[task_id]


def _pulls_all(connection: Connection, task_ids: Sequence[UUID]) -> dict[UUID, list[tuple[Any, ...]]]:
    """The pull requests each task opened (`_pulls`), read in one query for all of them (ADR-1191)."""
    return _pulls_of(task_ids, connection.execute(_PULLS, (list(task_ids),)).fetchall())


def _pulls_of(task_ids: Sequence[UUID], rows: Sequence[tuple[Any, ...]]) -> dict[UUID, list[tuple[Any, ...]]]:
    """The rows of `_PULLS` by task, every task of `task_ids` with a list (empty without a pull request)."""
    found: dict[UUID, list[tuple[Any, ...]]] = {task_id: [] for task_id in task_ids}
    for row in rows:
        found[row[0]].append(tuple(row[1:]))
    return found


PROMPT = "prompt"
"""The word of `waits_sent` for a prompt of the task that is not delivered yet: somebody wrote into the task while the
agent worked or before it starts again, and no result answers that prompt."""
EARLY = "early_stop"
"""The word for a task with an early stop nothing settled since (`agent_hub.tasks.pending.ended_early_sql`)."""
UNREAD = RESULT_UNREAD[1]
"""The word for a task whose agent has not read what its last turn left at work while the wake for it may still come
(`agent_hub.tasks.pending.unread_sql`), the reason of its attention record as well."""
ALL, EARLIER = "all", "earlier"
"""Of which main sessions a close needs the proof that it loses nothing (`waits_sent`, `proof`): of every one with the
live subagents and the pull requests (`pending.unsaved_sql`), or only of the earlier ones
(`pending.earlier_unsaved_sql`)."""
_WAITS = (
    f"SELECT k.id, {waits_sql('k.id')}, {ended_early_sql('k.id')}, {unread_sql('k.id', 'n.at')},"
    f" CASE n.proof WHEN '{ALL}' THEN {unsaved_sql('k.id')} WHEN '{EARLIER}' THEN {earlier_unsaved_sql('k.id')} END"
    " FROM unnest(%b::uuid[]) AS k(id) CROSS JOIN (SELECT %s::timestamptz AS at, %s::text AS proof) n"
)
"""What each task waits for (`agent_hub.tasks.pending`), NULL for nothing, whether an early stop of it is open, whether
a wake for what it left may still come at the time given (false without one), and what a close of it may lose, NULL for
nothing and where the caller asks no proof."""


def waits_sent(
    connection: Connection, task_ids: Sequence[UUID], *, early: datetime | None = None, proof: str | None = None
) -> Callable[[], dict[UUID, str]]:
    """What keeps each of the tasks from being closed although it is stored at rest: an undelivered prompt (`PROMPT`,
    `prompts.undelivered_sent`), else a wait or a silent device (`agent_hub.tasks.pending`, ADR-4681 section 6); a task
    nothing waits for is left out. The one check of every rule that closes a task from the hub's own facts - the rule
    of the ended pull requests (`complete_all`), the agent's own report (`agent_done`) and the delivered result
    (`agent_hub.tasks.delivered`). With `early`, the time now, a turn that is no end keeps the task as well: one that
    stopped early and nothing settled since (`EARLY`), or a last one that left an operation or a subagent at work whose
    result its agent has not read while the wake for it may still come (`UNREAD`); the agent's own report asks neither
    here, since it names the end - after an early stop only a report made later does (`_books_from`). With `proof` a
    task whose close may lose files or the text of an open terminal is kept as well: every close the hub makes later
    than the turn's own end asks for `ALL`, and the booking at that end for `EARLIER` (ADR-4681 section 8).
    Four statements for one task and for many, sent now and read by the returned function (ADR-1191)."""
    ids = list(task_ids)
    sent = connection.execute(_WAITS, (ids, early, proof))
    undelivered = prompts.undelivered_sent(connection, ids)

    def read() -> dict[UUID, str]:
        found: dict[UUID, str] = {}
        for task_id, wait, stopped_early, unread, unsaved in sent.fetchall():
            no_end = EARLY if stopped_early else UNREAD if unread else None
            word = wait or (no_end if early is not None else None) or unsaved
            if word is not None:
                found[task_id] = word
        return found | dict.fromkeys(undelivered(), PROMPT)

    return read


def waits(connection: Connection, task_id: UUID, *, proof: str | None = None) -> str | None:
    """`waits_sent` of the one task: the word of what it waits for, None for nothing."""
    return waits_sent(connection, [task_id], proof=proof)().get(task_id)


def _before_close(
    connection: Connection, task_ids: Sequence[UUID], now: datetime
) -> tuple[dict[UUID, list[tuple[Any, ...]]], set[UUID], set[UUID], dict[UUID, datetime], set[UUID]]:
    """What `complete_all` reads of its open tasks after their attention records are refreshed: their pull requests
    (`_PULLS`), the tasks of the overview's "No agent" (`_CALM`) and those with a running session (`_RUNNING`) or of
    which something waits, whose work did not end or whose close may lose files (`waits_sent`), when each was
    reopened (`_REOPENED`) and which keep a to-do open (`_TODOS_OPEN`, only while the switch `task_todos` is on). The
    statements go out together and are read after the last one is sent: in the pipeline of a report (`report`) that is
    one wait instead of one each (ADR-1191). They read the open tasks; `complete_all` takes the verdicts of its
    candidates among them (`_busy_of`, `_reopened`)."""
    ids = list(task_ids)
    if not ids:
        return {}, set(), set(), {}, set()
    waiting = waits_sent(connection, ids, early=now, proof=ALL)
    sent = (
        connection.execute(_PULLS, (ids,)),
        connection.execute(_CALM, (ids, list(NO_AGENT))),
        connection.execute(_RUNNING, (ids, list(RUNNING))),
        connection.execute(_REOPENED, (ids,)),
    )
    todos_sent = connection.execute(_TODOS_OPEN, (ids,)) if todos_held() else None
    pulls, calm, running, reopened = (cursor.fetchall() for cursor in sent)
    return (
        _pulls_of(ids, pulls),
        {cast(UUID, row[0]) for row in calm},
        {cast(UUID, row[0]) for row in running} | set(waiting()),
        _reopened(reopened),
        set() if todos_sent is None else {cast(UUID, row[0]) for row in todos_sent.fetchall()},
    )


def complete_if_done(
    connection: Connection,
    task_id: UUID,
    now: datetime,
    effects: Effects,
    *,
    held: Mapping[UUID, str | None] | None = None,
) -> Verdict:
    """Apply the rule to one task and book it as completed when it holds (module docstring; `complete_all` of the one
    task)."""
    return complete_all(connection, [task_id], now, effects, held=held)[task_id]


_bound: dict[str, bool] = {"todos": False}
_TODOS_OPEN = "SELECT id FROM hub.task WHERE id = ANY(%s) AND open_todos > 0"
"""The tasks of the candidates that keep a to-do open: one statement on the primary key of `hub.task`, reading the count
the task keeps (`hub.task.open_todos`), never counting rows."""


def bind(switches: Switches) -> None:
    """Keep whether this hub process holds a task with an open to-do (the switch `task_todos`): the app binds its
    switches when it is built (`agent_hub.app.create_app`), the job `contexts.pulls_done` before each pass; code that
    runs without either books as a hub with the switch off."""
    _bound["todos"] = switches.enabled(TASK_TODOS)


def todos_held() -> bool:
    """Whether an open to-do keeps a task open in this hub process (`bind`)."""
    return _bound["todos"]


def _todos_open(connection: Connection, task_ids: Sequence[UUID]) -> set[UUID]:
    if not task_ids or not todos_held():
        return set()
    return {row[0] for row in connection.execute(_TODOS_OPEN, (list(task_ids),)).fetchall()}


def complete_all(
    connection: Connection,
    task_ids: Sequence[UUID],
    now: datetime,
    effects: Effects,
    *,
    held: Mapping[UUID, str | None] | None = None,
    locked: Mapping[UUID, TaskRow] | None = None,
    close_at_most: int | None = None,
) -> dict[UUID, Verdict]:
    """Apply the rule to each task and book those for which it holds as completed (module docstring), by task; `held`
    is what of a merge keeps each task of a report open (`obligations.holds_all`), read once for all of them. The work
    every task needs is done once for all of them (ADR-1191: a page of `MAX_ITEMS` items of many tasks): their rows
    locked in the order of their IDs (`lock_tasks`), the attention records of the open ones refreshed together
    (`attention_store.refresh_all`), their pull requests, whether an agent works on them and when they were reopened
    read in one query each, sent together (`_before_close`), and the close of every task the rule books
    (`_close_all`). `locked`: the rows of every task of `task_ids`, which the caller locked in this transaction and
    has not changed since (`_report`): they are not locked and read a second time. `close_at_most`: how many of the
    tasks the rule books are closed here, the first by task ID (`CLOSE_IN_REQUEST` for a report); each other one is
    `open` with `waiting` `completing`, and the job `contexts.pulls_done` closes it (None: every one is closed here)."""
    ids = sorted(set(task_ids))
    # every task of a link exists (foreign key)
    tasks = lock_tasks(connection, ids) if locked is None else {task_id: locked[task_id] for task_id in ids}
    unclosed = [task_id for task_id in ids if tasks[task_id].state != CLOSED]
    # the record reads the outcomes too: a pull request still open is what the record names (attention rule 6)
    attention_store.refresh_all(connection, unclosed, now, effects)
    # the reads before the close go out together, after the refresh (`_CALM` reads the refreshed records)
    # `running` also names the tasks of which something waits or whose work did not end (E-106, `waits_sent`)
    pulls, calm, running, reopened, todos = _before_close(connection, unclosed, now)
    verdicts = {task_id: Verdict(ALREADY_CLOSED) for task_id in ids if task_id not in pulls}
    candidates: list[UUID] = []
    for task_id in unclosed:
        found = _waiting(connection, task_id, pulls[task_id], held)
        if found is None:
            candidates.append(task_id)
        else:
            verdicts[task_id] = Verdict(OPEN, found)
    # the second condition of a finished task (pull-request-records.md): no to-do of it is open
    for task_id in todos.intersection(candidates):
        verdicts[task_id] = Verdict(OPEN, TODOS_OPEN)
    candidates = [task_id for task_id in candidates if task_id not in todos]
    busy = _busy_of(candidates, calm, running)
    closing: list[tuple[TaskRow, list[tuple[Any, ...]]]] = []
    for task_id in candidates:
        when = reopened.get(task_id)
        if task_id in busy:
            verdicts[task_id] = Verdict(OPEN, AGENT)
        elif when is not None and max(row[4] for row in pulls[task_id]) <= when:
            verdicts[task_id] = Verdict(OPEN, REOPENED)
        elif close_at_most is not None and len(closing) >= close_at_most:
            verdicts[task_id] = Verdict(OPEN, COMPLETING)
        else:
            closing.append((tasks[task_id], pulls[task_id]))
            verdicts[task_id] = Verdict(COMPLETED)
    if closing:
        _close_all(connection, closing, now, effects)
    return {task_id: verdicts[task_id] for task_id in ids}


def _waiting(
    connection: Connection, task_id: UUID, pulls: list[tuple[Any, ...]], held: Mapping[UUID, str | None] | None
) -> str | None:
    """The rule's step 2 for one open task (`complete_all`): `pulls_open`, what of a merge keeps it open (ADR-1153), or
    None when every pull request it opened ended and no merge owes anything."""
    if not pulls or any(row[2] not in FINAL_OUTCOMES for row in pulls):
        return PULLS_OPEN
    # ADR-1153: a merge never waives Review 2 or its fixes
    return obligations.holds(connection, task_id) if held is None else held[task_id]


def _close_all(
    connection: Connection, closing: Sequence[tuple[TaskRow, list[tuple[Any, ...]]]], now: datetime, effects: Effects
) -> None:
    """Book the tasks the rule holds for as completed (module docstring), each step of a close once for all of them
    (ADR-1191): close them (`taskstate.close_tasks`), stop their sessions (`service.stop_sessions_all`), refresh their
    attention records once after both (`attention_store.refresh_all`: closing and stopping each refreshed them before,
    so a completing page derived every record of its tasks three times), append the audit rows of each task - its
    sessions' and its `task.close` - in the order of the tasks, and send the `task` frame of each with the rows read
    together."""
    from agent_hub.tasks.service import stop_sessions_all  # noqa: PLC0415 - the service is the tasks area's writer

    # the read of the parked orchestrators of the closed tasks goes out with the close and is taken after the reads of
    # the stop, which wait anyway: no wait of its own in the pipeline of `report` (ADR-1191, V9)
    revocations: list[Callable[[], None]] = []
    closed = close_tasks(
        connection, [task for task, _pulls in closing], now, HUB, effects, refresh=False, deferred=revocations
    )
    stopped: list[AuditRow] = []
    stop_sessions_all(connection, closed, now, HUB, effects, audits=stopped, derive=False)
    for revoke in revocations:
        revoke()
    # closed by this request: their records need only the state and the counters (`attention_store.read_closed_all`)
    attention_store.refresh_all(connection, [task.id for task in closed], now, effects, closed=True)
    audits: list[AuditRow] = []
    for task, (_task, pulls) in zip(closed, closing, strict=True):
        last = max(pulls, key=lambda row: (row[3], row[4]))
        detail = {
            "by": "system",
            "reason": REASON,
            "pulls": len(pulls),
            "epoch": last[0],
            "tag": last[1],
            "outcome": last[2],
            "at": format_time(last[3]),
        }
        audits += [row for row in stopped if row.task_id == task.id]
        audits.append(audit_row(HUB, "task.close", task, now, detail=detail))
    append_audits(connection, audits)
    found = rows.tasks_json(connection, [task.id for task in closed])
    for task in closed:
        effects.org_frame(task.org_id, "task", found[task.id])


def _reported(connection: Connection, task_id: UUID) -> tuple[UUID, UUID, UUID | None] | None:
    """`(operation, session, triggered_by)` of the task's newest `task.complete` of a main session accepted after its
    newest prompt and requested in that session's last turn (after the end of its turn before: its newest `idle` before
    its newest `working`, device clock, as `agent_hub.attention.store` reads a turn) - a report of an earlier turn does
    not answer what came since (`agent_done` step 1); None without one."""
    found = connection.execute(
        "SELECT o.id, o.session_id, o.triggered_by FROM hub.operation o"
        " JOIN hub.session s ON s.id = o.session_id AND s.depth = 0"
        " WHERE o.task_id = %(task)s AND o.type = %(type)s AND o.state = ANY(%(states)s)"
        " AND COALESCE(o.decided_at, o.created_at) > COALESCE((SELECT max(e.received_at) FROM hub.event e"
        " JOIN hub.task t ON t.id = e.task_id AND t.wg_id = e.scope_id"
        " WHERE e.task_id = %(task)s AND e.kind = 'prompt'), '-infinity'::timestamptz)"
        " AND o.created_at > COALESCE((SELECT max(i.at) FROM hub.session_transition i WHERE i.session_id = s.id"
        " AND i.state = 'idle' AND i.seq < (SELECT max(w.seq) FROM hub.session_transition w WHERE w.session_id = s.id"
        " AND w.state = 'working')), '-infinity'::timestamptz)"
        " ORDER BY o.created_at DESC, o.id DESC LIMIT 1",
        {"task": task_id, "type": COMPLETE_TYPE, "states": list(REPORTED)},
    ).fetchone()
    return None if found is None else (cast(UUID, found[0]), cast(UUID, found[1]), cast(UUID | None, found[2]))


def _link_pending(connection: Connection, task_id: UUID) -> bool:
    """A session of the task created a pull request whose link has not reached the hub yet: the runner registers links
    in the background (`agent_runner.contexts.prlinks`), so a link may arrive after the end of the turn. The task waits
    for it (then its record names the pull request); fails safe - a link that never arrives keeps the task open for a
    person."""
    found = connection.execute(
        "SELECT 1 FROM hub.operation o WHERE o.task_id = %(task)s AND o.type = 'github.create_pull_request'"
        " AND o.state = 'succeeded' AND o.created_at > COALESCE((SELECT max(l.created_at) FROM hub.pr_link l"
        " WHERE l.task_id = %(task)s AND l.session_id IS NOT NULL), '-infinity'::timestamptz) LIMIT 1",
        {"task": task_id},
    ).fetchone()
    return found is not None


def link_pending(connection: Connection, task_id: UUID) -> bool:
    """`_link_pending` for `agent_hub.tasks.delivered`."""
    return _link_pending(connection, task_id)


def link_ended(wg_id: UUID, epoch: int, tag: str) -> None:
    """After the commit that stored the end of a pull request with its link: the signal `pr_link.ended`, on which every
    task that took part in it is looked at (`agent_hub.tasks.signals`)."""
    signals.emit("pr_link.ended", wg_id=wg_id, epoch=epoch, tag=tag)


def outcomes_of(connection: Connection, task_id: UUID) -> list[str | None]:
    """What became of each pull request the task opened (`_pulls`), None while it is open."""
    return [cast(str | None, row[2]) for row in _pulls(connection, task_id)]


def reopened_at(connection: Connection, task_id: UUID) -> datetime | None:
    """When the task was last reopened (`_REOPENED`), None when it never was."""
    return _reopened(connection.execute(_REOPENED, ([task_id],)).fetchall()).get(task_id)


def agent_done(
    connection: Connection, task: TaskRow, now: datetime, effects: Effects, *, turns_ended: Collection[UUID] = ()
) -> TaskRow | None:
    """Book the locked task as done by its agent when it reported so and the steps hold (module docstring): the closed
    row, None when it stays open. Called at the end of `refresh_task`, after the task's attention record was derived.
    `turns_ended`: the sessions whose turn ends with the transition being recorded. Unless the reporting session is one
    of them, the hub books the task after that turn, so the device must have shown that the close loses nothing
    (`waits_sent`, `proof`); a caller that names none always asks for that proof. At the end of the reporting turn only
    the earlier main sessions of the task need it: the agent named the end of its own work, not of theirs."""
    reported = _done_report(connection, task, turns_ended)
    if reported is None:
        return None
    from agent_hub.tasks.service import stop_sessions  # noqa: PLC0415 - the service is the tasks area's writer

    operation, session, person = reported
    actor = Actor(MAIN_AGENT, session)
    closed = close_task(connection, task, now, actor, effects)
    stop_sessions(connection, closed, now, actor, effects)
    detail = {"by": "agent", "reason": AGENT_REASON, "operation": str(operation)}
    # the person the agent acted for, while still a member of the task's org (as on the registration's row)
    behalf = person if person is not None and is_member(connection, closed.org_id, person) else None
    audit(connection, actor, "task.close", closed, now, detail=detail, session_id=session, on_behalf_of=behalf)
    effects.org_frame(closed.org_id, "task", rows.task_json(connection, task.id) or {})
    return closed


def _done_report(
    connection: Connection, task: TaskRow, turns_ended: Collection[UUID] = ()
) -> tuple[UUID, UUID, UUID | None] | None:
    """The report (`_reported`) that books the task as done now, None while a step of `agent_done` does not hold. Reads
    alone: `agent_done` asks with the task locked, `recheck_reports` first without a lock (ADR-4716 section 7)."""
    if task.state != IDLE:
        return None
    reported = _reported(connection, task.id)
    if reported is None:
        return None
    proof = EARLIER if reported[1] in turns_ended else ALL
    if waits(connection, task.id, proof=proof) is not None or _link_pending(connection, task.id):
        return None
    pulls = _pulls(connection, task.id)
    # ADR-1153: an open obligation of a merge, or a merge whose review facts were never read, is no done task either
    # the second condition of a finished task (pull-request-records.md): an open to-do keeps it open
    if (
        any(row[2] not in FINAL_OUTCOMES for row in pulls)
        or obligations.holds(connection, task.id) is not None
        or _todos_open(connection, [task.id])
    ):
        return None
    if not _books_from(connection, task.id, reported[0]) or _busy(connection, task):
        return None
    return reported


_AFTER_STOP = f"SELECT o.created_at > {stopped_at_sql('o.task_id')} FROM hub.operation o WHERE o.id = %s"
"""Whether the operation was requested after the turn of its task's newest early stop ended (both times are the
device's); NULL without an early stop. Read by the primary key and `pending.stopped_at_sql`."""


def _books_from(connection: Connection, task_id: UUID, operation: UUID) -> bool:
    """Whether the task's attention record lets its agent's report `operation` book it (`agent_done` step 3). An early
    stop nothing settled holds it only against a report made before or in the stopped turn: the case of an earlier turn
    would hold a task its agent reported done after it for ever, since the answer to a mere question settles none."""
    record = connection.execute(
        "SELECT category, reason FROM hub.task_attention WHERE task_id = %s", (task_id,)
    ).fetchone()
    if record is None:
        return False
    if tuple(record) != ENDED_EARLY:
        return tuple(record) in BOOKED_FROM
    later = connection.execute(_AFTER_STOP, (operation,)).fetchone()
    return later is not None and later[0] is True


Reported = dict[UUID, dict[tuple[int, str], bool]]
"""The links whose outcome a report changed, by workgroup: `(epoch, tag)` with whether the link has an outcome now."""


def report(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    items: Sequence[Item],
    *,
    now: datetime,
    effects: Effects,
    root_key: bytes | None = None,
    booking: bool = False,
    reported: Reported | None = None,
) -> dict[str, Any]:
    """`POST /v1/device/pr-outcomes` in one transaction (module docstring); `root_key` lets a central executor report
    for sessions on platform devices (none: only the device's own sessions); `booking` (the switch `pr_outcomes_book`)
    leaves the links whose outcome the hub holds from its own state alone and counts their items (`_record`, `_HELD`,
    `agent_hub.tasks.hub_booking`). The statements go out in pipeline mode: a statement whose answer the request does
    not read (a kept row, an audit row, a notice) costs no wait of its own, and the reads that do not depend on one
    another go out together, so the page waits for the database a fixed number of times, whatever the number of its
    items (ADR-1191: a page of `MAX_ITEMS` items within its maximum). The links whose outcome changed go into
    `reported`: the caller stores their states and the figures after the commit
    (`agent_hub.contexts.linkstates.store_report`), not in this transaction, which holds the global audit lock from its
    first write on."""
    with connection.pipeline():
        body, changed = _report(
            connection, view, device, items, now=now, effects=effects, root_key=root_key, booking=booking
        )
    if reported is not None:
        reported.update(changed)
    return body


def _report(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    items: Sequence[Item],
    *,
    now: datetime,
    effects: Effects,
    root_key: bytes | None,
    booking: bool = False,
) -> tuple[dict[str, Any], Reported]:
    """The answer of `report` and the links whose outcome it changed."""
    scopes, facts = _links(connection, view, device, items, root_key=root_key)
    every = sorted({scope[2] for scope in scopes if scope is not None})
    found = [(item, scope) for item, scope in zip(items, scopes, strict=True) if scope is not None]
    # read with the links, without a lock: a closed task whose items change nothing is answered as before without its
    # row and without the global audit lock (`_quiet`, Review 1 of #2562, ADR-1191); only the other tasks are locked
    quiet = _quiet(items, scopes, facts, booking=booking)
    tasks = [task_id for task_id in every if task_id not in quiet]
    ordered = [(item, scope) for task_id in tasks for item, scope in found if scope[2] == task_id]
    # one lock order for every request: the links' rows, the audit lock, the tasks by their IDs. What is known of the
    # page - the links of every found item, the obligations its items can meet, the core pull requests they name and
    # the kept outcomes - is read once for all of them under their tasks' locks (ADR-1191: set queries, not one per
    # item) and kept current by the writes below; the locks and these reads go out together, and the server runs the
    # reads after the locks are held, so they cost one wait.
    # No task to lock: no lock at all (`lock_tasks_sent`). The main sessions (of every task of the page, quiet ones
    # too) and the core repositories, which only the answer needs, go with them.
    # The core repositories are those of every organization of the device, whatever organizations this page's items are
    # of: every answer names the whole list, so the device may take the newest one
    orgs = {UUID(org.org_id) for org in view.orgs} | {scope[0] for _item, scope in found}
    # the rows of the links first, before the audit lock of `lock_tasks_sent`: the one order of every writer of them
    # (`agent_hub.contexts.same`, "Lock order"); sent with the rest, its answer read below (`_displaced`)
    holding = (
        same.hold_rows(connection, [(scope[1], item.epoch, item.tag) for item, scope in ordered]) if ordered else None
    )
    locking = lock_tasks_sent(connection, tasks)
    knowing = obligations.page_sent(
        connection, [(scope[1], item.epoch, item.tag) for item, scope in found], tasks, _named(found)
    )
    outcomes = _outcomes_sent(connection, ordered, booking=booking)
    sessions_read = obligations.main_sessions_sent(connection, every, device)
    core_read = obligations.core_repos_sent(connection, orgs)
    locked = locking()
    kept = knowing()
    stored, booked = outcomes()
    sessions, core = sessions_read(), core_read()
    gone = _displaced(items, scopes, quiet, [] if holding is None else holding.fetchall())
    if gone:
        scopes = [None if index in gone else scope for index, scope in enumerate(scopes)]
        ordered = [
            (item, scope)
            for task_id in tasks
            for item, scope in zip(items, scopes, strict=True)
            if scope is not None and scope[2] == task_id
        ]
        left = {scope[2] for _item, scope in ordered}
        tasks = [task_id for task_id in tasks if task_id in left]
    changed = _record(connection, device, ordered, now, stored, booked=booked)
    moved = {cast(UUID, row.task_id) for row in changed}
    for item, scope in ordered:
        # booked before this report, by the hub or by a device, whatever its time says: the hub's may equal GitHub's
        if item.outcome == stored[(scope[1], item.epoch, item.tag)][0] == "merged":
            obligations.confirmed(obligations.Link(*scope, item.epoch, item.tag), item.reviews, now, kept)
        if _oblige(connection, item, scope, now, kept=kept):
            moved.add(scope[2])
    # the obligations, steps and facts of every item in one statement each, and a fix pull request that merged closes
    # what it fixed; its reads go out before the audit rows are appended, whose read of the chain's head waits anyway
    settling = obligations.settle_page_sent(connection, kept, tasks, now)
    append_audits(connection, changed)  # in the order of the changes, with one lock and one read of the chain's head
    held = settling()
    for task_id in sorted(cast(obligations.Page, kept.page).moved):
        effects.signal(LINKS_SIGNAL, task_id=task_id)  # what the lists of the links show of an obligation, its figure
    verdicts = complete_all(connection, tasks, now, effects, held=held, locked=locked, close_at_most=CLOSE_IN_REQUEST)
    verdicts.update({task_id: Verdict(ALREADY_CLOSED) for task_id in quiet})
    # new link counts and maybe the "no PR" mark (PR-LINKS), the rows read once; a completed task was framed
    mark_frames(connection, effects, [task_id for task_id in sorted(moved) if verdicts[task_id].state != COMPLETED])
    if not any(verdict.state == COMPLETED for verdict in verdicts.values()):
        unchanged()
    answers = [
        _answer(connection, device, item, scope, verdicts=verdicts, kept=kept, sessions=sessions)
        for item, scope in zip(items, scopes, strict=True)
    ]
    asked = _facts_asked(kept, items, scopes)
    fell_back = _fallbacks(connection, asked, items, scopes, cast(obligations.Page, kept.page))
    for index in asked:
        answers[index]["read_reviews"] = True
        if index in fell_back:
            answers[index]["review2_fallback"] = fell_back[index]
    return {"items": answers, **({"core_repos": core} if core else {})}, _changed(changed, ordered)


def _displaced(
    items: Sequence[Item],
    scopes: Sequence[tuple[UUID, UUID, UUID] | None],
    quiet: Collection[UUID],
    held: Sequence[tuple[Any, ...]],
) -> set[int]:
    """The positions of the items whose link is not their session's and task's any more: `held` names both of each link
    as the report locked it (`same.hold_rows`), after the read without a lock (`_links`) that found the item. Another
    session took the link over in between (`agent_hub.contexts.store.take_adopted`), or it is gone: the item is not
    found and changes nothing, neither on the link nor on the task it was read with. An item of a `quiet` task is
    answered from that read alone and writes nothing."""
    now = {(row[2], int(row[3]), str(row[4])): (row[0], row[1]) for row in held}
    return {
        index
        for index, (item, scope) in enumerate(zip(items, scopes, strict=True))
        if scope is not None
        and scope[2] not in quiet
        and now.get((scope[1], item.epoch, item.tag)) != (scope[2], UUID(item.session_id))
    }


def _changed(audited: Sequence[AuditRow], ordered: Sequence[tuple[Item, tuple[UUID, UUID, UUID]]]) -> Reported:
    """The links whose outcome this report changed (`Reported`); the last item of a link decides, as in `_record`."""
    written = {(row.wg_id, row.detail["epoch"], row.target_id) for row in audited}
    found: Reported = {}
    for item, (_org, wg_id, _task) in ordered:
        if (wg_id, item.epoch, item.tag) in written:
            found.setdefault(wg_id, {})[(item.epoch, item.tag)] = item.outcome in FINAL_OUTCOMES
    return found


def _fallbacks(
    connection: Connection,
    asked: Sequence[int],
    items: Sequence[Item],
    scopes: Sequence[tuple[UUID, UUID, UUID] | None],
    page: obligations.Page,
) -> dict[int, str]:
    """The model a Review 2 may name beside the decided one for each asked item (ADR-1882 amendment of 2026-12-23):
    for an item that names a core pull request of the hub's list (`pull`, `page`), when any task linked to that pull
    request fell back or cannot start the preferred model (`review2_fallback.models_of_pulls`, as every gate reads it);
    for any other item, when the link's own task fell back or cannot start it (`review2_fallback.models_of_tasks`). A
    few statements for the whole answer: two per kind of item, and one more per preferred model in effect."""
    pulls: dict[int, tuple[UUID, int]] = {}
    tasks: dict[int, UUID] = {}
    for index in asked:
        item, scope = items[index], cast(tuple[UUID, UUID, UUID], scopes[index])
        pull = None if item.pull is None else page.pull(obligations.name_of(scope[0], item.pull))
        if pull is not None:
            pulls[index] = pull
        else:
            tasks[index] = scope[2]
    by_pull = review2_fallback.models_of_pulls(connection, pulls.values()) if pulls else {}
    by_task = review2_fallback.models_of_tasks(connection, tasks.values()) if tasks else {}
    found = {index: by_pull[pull] for index, pull in pulls.items() if pull in by_pull}
    found.update({index: by_task[str(task)] for index, task in tasks.items() if str(task) in by_task})
    return found


def _answer(
    connection: Connection,
    device: UUID,
    item: Item,
    scope: tuple[UUID, UUID, UUID] | None,
    *,
    verdicts: Mapping[UUID, Verdict],
    kept: obligations.Known,
    sessions: dict[UUID, UUID | None],
) -> dict[str, Any]:
    """The answer of one item (module docstring): its task's verdict and its link's obligation."""
    answer: dict[str, Any] = {"epoch": item.epoch, "tag": item.tag, "found": scope is not None}
    if scope is not None:
        answer["task"] = verdicts[scope[2]].json(scope[2])
        owed = kept.obligations.get((scope[1], item.epoch, item.tag))
        shown = obligations.answer(connection, owed, device, sessions)
        if shown is not None:
            answer["obligation"] = shown
    return answer


def _facts_asked(
    kept: obligations.Known, items: Sequence[Item], scopes: Sequence[tuple[UUID, UUID, UUID] | None]
) -> list[int]:
    """The positions of the items whose review facts the device reads for its next report (`read_reviews`, module
    docstring, "Obligations"; only a device that reads them carries `reviews`): at most `FACTS_PER_ANSWER`, the links
    never read first, then the re-reads, each in the order asked, so no link waits behind re-reads for ever."""
    ranked: list[tuple[int, int]] = []
    for index, (item, scope) in enumerate(zip(items, scopes, strict=True)):
        if scope is None or item.outcome != "merged" or item.reviews is None:
            continue
        rank = obligations.facts_rank(kept, obligations.Link(*scope, item.epoch, item.tag))
        if rank is not None:
            ranked.append((rank, index))
    return [index for _rank, index in sorted(ranked)[: obligations.FACTS_PER_ANSWER]]


def _named(found: Sequence[tuple[Item, tuple[UUID, UUID, UUID]]]) -> dict[obligations.Name, bool]:
    """The pull requests the merged items of a page name (`pull`), each once, and whether a review the hub carried over
    can change the facts of one of its items (`obligations.counts_carried`)."""
    names: dict[obligations.Name, bool] = {}
    for item, scope in found:
        if item.outcome == "merged" and item.pull is not None:
            name = obligations.name_of(scope[0], item.pull)
            names[name] = names.get(name, False) or obligations.counts_carried(item.reviews)
    return names


def _oblige(
    connection: Connection,
    item: Item,
    scope: tuple[UUID, UUID, UUID],
    now: datetime,
    *,
    kept: obligations.Known,
) -> bool:
    """The obligation of the item's link (module docstring, "Obligations"; its task is locked): the review facts of a
    merged link (`obligations.observe`) and the instruction the device handed (`obligations.instructed`); True when the
    link's obligation opened. A core pull request the item names (`pull`) is the one of the hub's list (`hub.core_repo`
    of the task's organization); another repository is ignored. `kept` is what the report read of its page
    (`obligations.page_sent`): no statement runs here, what the item adds is written after the last one."""
    link = obligations.Link(*scope, item.epoch, item.tag)
    key = (scope[1], item.epoch, item.tag)
    before = kept.obligations.get(key)
    if item.outcome == "merged":
        page = cast(obligations.Page, kept.page)
        pull = None if item.pull is None else page.pull(obligations.name_of(scope[0], item.pull))
        obligations.observe(connection, link, item.reviews, now, pull, kept=kept)
    if item.instructed is not None:
        obligations.instructed(connection, link, item.instructed, now, kept)
    return before is None and kept.obligations.get(key) is not None


_WATCHED = (
    f"SELECT l.wg_id, l.epoch, l.tag, l.task_id, l.session_id, t.org_id, w.state, w.checked_at, {HUB_OUTCOME}"
    " FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id"
    " JOIN hub.pr_link_watch w ON w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag"
    " WHERE {scope} AND t.state <> 'closed' AND l.session_id IS NOT NULL"
    " AND ((l.outcome IS NULL AND w.state = 'merged')"
    f" OR (l.outcome IS NULL AND w.state = 'closed' AND {HUB_OUTCOME})"
    f" OR (l.outcome = 'closed' AND w.state IN ('clean', 'conflict') AND {HUB_OUTCOME}))"
    " AND NOT EXISTS (SELECT 1 FROM hub.audit a WHERE a.task_id = l.task_id AND a.action = 'pr.outcome'"
    " AND a.target_id = l.tag AND (a.detail ->> 'epoch')::int = l.epoch AND a.at >= w.checked_at)"
)
"""The pull requests of open tasks whose outcome the hub settles from the watch (module docstring "Outcomes the watch
settles") and whose kept state says otherwise: reported `merged` without an outcome - every link a session made, also
one whose device reports it to `POST /v1/device/pr-outcomes` but has not yet (a merge is final) -, or, only for a link
no device reports (`agent_hub.contexts.watch.HUB_OUTCOME`, which stays watched while it is `closed`), reported `closed`
without an outcome, or read `clean` or `conflict` after it was booked `closed` (reopened). A device's link is never
booked `closed` from the watch: a booked link leaves the watch, and its device reports only pull requests that ended,
so a pull request reopened after that read would stay `closed` for ever. An outcome recorded at or after the watch's
read wins over it (a device's report, or this job's own booking that the next read has not confirmed): the read is
older than what the link knows.
The last column says whether no device reports the link."""


def watched_outcomes(connection: Connection) -> list[tuple[UUID, int, str, UUID]]:
    """`(wg, epoch, tag, task)` of every link `settle_watched` books now (`_WATCHED`)."""
    rows = connection.execute(_WATCHED.format(scope="TRUE")).fetchall()
    return [(row[0], row[1], row[2], row[3]) for row in rows]


def settle_watched(
    connection: Connection, link: tuple[UUID, int, str, UUID], now: datetime, effects: Effects
) -> Verdict | None:
    """Book the outcome the watch read for one link of `watched_outcomes` (module docstring, "Outcomes the watch
    settles") in the lock order of `report` - the link, the audit lock, the task - and apply the rule to its task: the
    verdict, None when the link no longer needs it (its task closed, or it moved to another task or a report changed
    it meanwhile).
    `merged` or `closed` is booked at the hub's time of the read that saw it (GitHub's time stays on the device),
    `clean` or `conflict` makes it open again; audited `pr.outcome {epoch, outcome}` with the hub as actor. A merged
    link a device reports waits for that device's review facts (`obligations.waits_for_facts`, ADR-1153): the hub
    keeps the first, unread row of its facts."""
    wg_id, epoch, tag, task_id = link
    held = same.hold_rows(connection, [(wg_id, epoch, tag)]).fetchone()
    if held is None or held[0] != task_id:
        return None
    lock_task(connection, task_id)
    scope = "l.wg_id = %s AND l.epoch = %s AND l.tag = %s"
    row = connection.execute(_WATCHED.format(scope=scope), (wg_id, epoch, tag)).fetchone()
    if row is None:
        return None
    session_id, org_id, state, checked_at, unreported = row[4], row[5], row[6], row[7], row[8]
    outcome = state if state in FINAL_OUTCOMES else "open"
    _store(connection, (wg_id, epoch, tag), outcome, checked_at, now)
    if outcome == "merged" and not unreported:
        # ADR-1153: the device that reports the link reads the review facts at the merged head; until they arrive the
        # merge keeps its task open (`reviews`) - the absence of facts is never taken as clean reviews
        merged = obligations.Link(org_id, wg_id, task_id, epoch, tag)
        obligations.observe(connection, merged, obligations.UNKNOWN, now)
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=OUTCOME_AUDIT,
            result="ok",
            org_id=org_id,
            wg_id=wg_id,
            task_id=task_id,
            session_id=session_id,
            target_kind="pr_link",
            target_id=tag,
            detail={"epoch": epoch, "outcome": outcome},
        ),
    )
    verdict = complete_if_done(connection, task_id, now, effects)
    if verdict.state != COMPLETED:
        mark_frame(connection, effects, task_id)  # new link counts (PR-LINKS); a completed task was framed
    return verdict


RECONCILE_MAX = 200
"""The tasks one pass of `pulls_ended` names at most (the rest in the next pass, `contexts.pulls_done`)."""
_ENDED = (
    f"SELECT c.id FROM (SELECT t.id FROM hub.task t WHERE t.state <> 'closed' AND t.state NOT IN {_WAITING_SQL}"
    " AND EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.task_id = t.id AND l.session_id IS NOT NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.task_id = t.id AND l.session_id IS NOT NULL"
    " AND (l.outcome IS NULL OR l.outcome <> ALL(%(final)s)))"
    " AND NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = t.id AND s.state = ANY(%(running)s))"
    f" AND NOT ({_INSTRUCTED.format(task='t.id')})"
    " AND EXISTS (SELECT 1 FROM hub.task_attention a WHERE a.task_id = t.id"
    f" AND ((a.category = ANY(%(calm)s) AND a.{_NOT_AWAITED}) OR a.{_NOT_ASKED}))"
    f" AND NOT EXISTS (SELECT 1 FROM hub.merge_obligation o WHERE o.task_id = t.id AND {obligations.UNMET})"
    f" AND NOT {obligations.facts_pending('t.id')}"
    " ORDER BY t.id OFFSET 0) c"
    # a scalar sub-select, not NOT EXISTS: the planner makes that one a join and reads every task's transitions for it
    " WHERE (SELECT true FROM hub.task_transition r JOIN hub.task_transition p ON p.task_id = r.task_id"
    " AND p.seq = r.seq - 1 WHERE r.task_id = c.id AND p.state = 'closed' AND r.state <> 'closed'"
    " AND r.at >= (SELECT max(m.outcome_seen_at) FROM hub.pr_link m WHERE m.task_id = c.id"
    " AND m.session_id IS NOT NULL) LIMIT 1) IS NULL"
    f" AND {waits_sql('c.id')} IS NULL AND NOT {ended_early_sql('c.id')}"
    f" AND NOT {unread_sql('c.id', '%(now)s::timestamptz')} AND {unsaved_sql('c.id')} IS NULL"
    " ORDER BY c.id LIMIT %(limit)s"
)
"""The open tasks the rule may book now (module docstring, "Reconciliation"): every pull request they opened ended, no
session runs or starts, their attention record is the overview's "No agent" and names no due continuation of a refused
turn, nobody reopened them since their last outcome arrived, no obligation of a merge is open and no merge waits for its
review facts (the device's report that brings them applies the rule itself), nothing of them waits, no early stop of any
turn is unsettled, no wake for a result the last turn left may still come, and a close loses nothing
(`agent_hub.tasks.pending`) - the steps `complete_all` decides again under the task's lock. So a task the rule cannot
book now is no candidate, and no such task holds a place of the pass; only an undelivered prompt, which its delivery
soon ends, is read by `complete_all` alone.

Whether somebody reopened a task, whether something of it waits and whether an early stop of it is unsettled is asked
last, of the tasks `c` every other condition left (`OFFSET 0` keeps the planner from merging the two), by the primary
key of `hub.task_transition`: as one more anti join the statement read the transitions of every task the hub ever had,
100,000 rows and up to 1,400 pages of the disk per pass at 20,000 tasks, and once took 267 ms (ADR-1191; V9 of the hub
call inventory)."""
_ENDED_TODOS = _ENDED.replace(" ORDER BY t.id", " AND t.open_todos = 0 ORDER BY t.id")
"""`_ENDED` while an open to-do keeps a task open (`bind`): a task with one is no candidate either."""


CLOSES_LINKS = 50
"""How many of a task's pull requests `closes_sql` looks at, each time the newest ended and the oldest open ones."""


def closes_sql() -> str:
    """SQL, a boolean over a row `t` of `hub.task` that is idle: the hub books it as finished within its next passes
    (`agent_hub.attention.derive.Inputs.closes`, ADR-4783) - every pull request the task opened ended or was read as
    merged (`settle_watched` books that), and no other step of the rule holds it open, as `_ENDED` asks them, at
    `%(now)s`. The booking decides again; a record is at most one pass behind it. What waits, an early stop, an unread
    result and what a close may lose (`agent_hub.tasks.pending`) are asked last, of a task everything else lets close.

    Every lookup asks for rows in the order of an index that leads with the task (`pr_link_task_ended`,
    `pr_link_task_open`), as the other reads of the attention record do (ADR-1191). A report of the task's agent
    (`agent_done`) needs no look here: it is booked in the transaction that ends its turn."""
    own = "FROM hub.pr_link l WHERE l.task_id = t.id AND l.session_id IS NOT NULL"
    ended = f"(SELECT l.outcome_seen_at {own} AND l.outcome IS NOT NULL ORDER BY l.outcome_seen_at DESC LIMIT 1)"
    opened = f"(SELECT true {own} AND l.outcome IS NULL ORDER BY l.created_at LIMIT 1)"
    unread = (
        f"(SELECT true FROM (SELECT l.wg_id, l.epoch, l.tag {own} AND l.outcome IS NULL ORDER BY l.created_at"
        f" LIMIT {CLOSES_LINKS}) l WHERE NOT EXISTS (SELECT 1 FROM hub.pr_link_watch w WHERE w.wg_id = l.wg_id"
        " AND w.epoch = l.epoch AND w.tag = l.tag AND w.state = 'merged') LIMIT 1)"
    )
    facts = (
        f"(SELECT true FROM (SELECT l.wg_id, l.epoch, l.tag, l.task_id, l.session_id, l.outcome {own}"
        f" AND l.outcome IS NOT NULL ORDER BY l.outcome_seen_at DESC LIMIT {CLOSES_LINKS}) l"
        f" WHERE {obligations.FACTS_PENDING} LIMIT 1)"
    )
    reopened = (
        "(SELECT true FROM hub.task_transition r JOIN hub.task_transition p ON p.task_id = r.task_id"
        " AND p.seq = r.seq - 1 WHERE r.task_id = t.id AND p.state = 'closed' AND r.state <> 'closed'"
        f" AND r.at >= {ended} LIMIT 1)"
    )
    held = (
        f"{waits_sql('t.id')} IS NULL AND NOT {ended_early_sql('t.id')}"
        f" AND NOT {unread_sql('t.id', '%(now)s::timestamptz')} AND {unsaved_sql('t.id')} IS NULL"
    )
    todos = "t.open_todos = 0 AND " if todos_held() else ""
    return (
        f"CASE WHEN COALESCE({todos}({ended} IS NOT NULL OR {opened}) AND {unread} IS NULL AND {facts} IS NULL"
        f" AND NOT EXISTS (SELECT 1 FROM hub.merge_obligation o WHERE o.task_id = t.id AND {obligations.UNMET})"
        f" AND {reopened} IS NULL, false) THEN COALESCE({held}, false) ELSE false END"
    )


def pulls_ended(connection: Connection, now: datetime, limit: int = RECONCILE_MAX) -> list[UUID]:
    """The tasks the job `contexts.pulls_done` applies the rule to, each in its own transaction (`complete_if_done`;
    `_ENDED`), by task ID."""
    found = connection.execute(_ENDED_TODOS if todos_held() else _ENDED, ended_params(now, limit)).fetchall()
    return [cast(UUID, row[0]) for row in found]


def ended_params(now: datetime, limit: int = RECONCILE_MAX) -> dict[str, Any]:
    """The parameters of `_ENDED` and `_ENDED_TODOS` for a pass at `now`."""
    states = {"final": list(FINAL_OUTCOMES), "running": list(RUNNING), "calm": list(NO_AGENT)}
    return {**states, "now": now, "limit": limit}


def pending_reports(connection: Connection) -> list[UUID]:
    """The idle tasks with a `task.complete` of a main session accepted after their newest prompt: the candidates of
    `recheck_reports` (the steps of `agent_done` decide)."""
    found = connection.execute(
        "SELECT DISTINCT o.task_id FROM hub.operation o JOIN hub.task t ON t.id = o.task_id AND t.state = %(idle)s"
        " WHERE o.type = %(type)s AND o.state = ANY(%(states)s) AND COALESCE(o.decided_at, o.created_at) >"
        " COALESCE((SELECT max(e.received_at) FROM hub.event e WHERE e.task_id = o.task_id AND e.scope_id = t.wg_id"
        " AND e.kind = 'prompt'), '-infinity'::timestamptz) ORDER BY o.task_id",
        {"idle": IDLE, "type": COMPLETE_TYPE, "states": list(REPORTED)},
    ).fetchall()
    return [cast(UUID, row[0]) for row in found]


def report_holds(connection: Connection, task_id: UUID) -> bool:
    """Whether `recheck_reports` would book the task, read without any lock (`_done_report`): most candidates stay open
    for as long as a person or a pull request takes, and each took the global audit lock in every pass before."""
    task = read_task(connection, task_id)
    return task is not None and _done_report(connection, task) is not None


def recheck_reports(connection: Connection, task_id: UUID, now: datetime, effects: Effects) -> bool:
    """Book one candidate of `pending_reports` when its steps hold now (its own transaction): whether it was booked."""
    task = lock_task(connection, task_id)
    if task is None:
        return False
    return agent_done(connection, task, now, effects) is not None
