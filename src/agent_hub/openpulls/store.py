"""The guard's decision for one open pull request (ADR-1517 section 2).

**Which pull requests.** Every pull request the hub keeps open in a listed, coordinated core repository
(`hub.core_pull`, ADR-1137; a repository the hub reads only for the overview of ADR-1516 is none) with a
responsible task, by the rule of ADR-1137 section 6 that the read routes answer (`agent_hub.pulls.tasks.responsible`):
the task of the newest `created` link while it is open, else the newest open task in a working role, else the closed
task of the newest `created` link, else the task its title names. A link by a read, a comment or a review names no
responsible task: a reviewer is not the author.

**The rule** (`step`, one pull request in the caller's transaction): the pull request is left alone when

1. it waits for a person: the hub keeps that wait as a row of its own (`agent_hub.personwaits`), never as a label on
   GitHub; a person ends it on agent.dfx.swiss, and no session starts one (ADR-2911);
2. the task is open and in the working mode `coordinator` (its hub drives the pull request, ADR-1417; it drives none of
   a closed task, whose mode stays on its row, so the mode of a closed task counts for nothing) - unless the hub handed
   this pull request back to the task (ADR-1417 addendum "The hand-back", `agent_hub.coordinator.store.handed_back`):
   from then on the task counts as a normal one for it - or its head adds nothing to its base, so the hub gives it no
   job (`agent_hub.coordinator.store.left_to_task`): a session that stopped before its first push is told as any other.
   The hub also drives it for another open task in the mode that opened it or is named by its title, once the
   responsible task is closed or out of the mode (`agent_hub.coordinator.store.driven_by_other`): then that task's
   session has the hub's jobs, so the responsible task is neither told that it leads the pull request nor reopened;
3. an agent of the task works: a session of any depth in a running state (`completion.RUNNING`), or an operation the
   task's session waits for (`accepted`, `executing`);
4. the newest main session is `stopping`, or ended its turn or ended less than `GUARD_AFTER` ago (a turn may end for
   a moment; HOT-51 and the conflict watch start their own attempts first; a person who just closed the task may
   still close the pull request); a notice of a refused row the session was not told of does not wait ("Refused
   rows"), nor does the first one of a pull request the hub no longer leads ("Left by the hub").

Rules 1, 3 and 4 hold for an open and a closed task alike.

5. while the switch `pull_supervision` is on (ADR-1490, the owner's decision of 2026-12-17, option A): the hub's
   supervision has woken a session for this head or escalated it, for any task (`hub.task_supervision`, a `woken` or
   `escalated` row whose `heads` name this pull request's row at exactly this head, whatever row is that task's
   newest). The supervision wakes the task that moved the head after a person's input, which need not be the
   responsible task (a task that pushed to, rebased or resolved the conflicts of another task's pull request). That
   head is the supervision's; neither guard wakes a session for it again. The skip is per head: a new head is decided
   again unless the supervision woke or escalated that one too. The one exception is a refused row the session was not
   told of ("Refused rows"): with its first notice or start the head is the guard's, which leads it from then on
   ("Again"), since the supervision takes no case for a head the guard ordered for. With the switch off the rule reads
   nothing, whatever rows exist;
6. the hub itself brings the pull request forward: it takes the base into the head and waits for the light checks of the
   new one, or its merge request waits for its turn to (`agent_hub.merging.basetake.leads`, ADR-1660 section 4). So a
   pull request that is only behind costs no turn of a session. The rule ends when the place of the base merge ends, a
   check of the new head fails or the hub's reason says that it does nothing more. A head with a refused row is told as
   before ("Refused rows"), since nothing merges it, and so is a task whose pull request the hub stopped leading ("Left
   by the hub"). It is read after rules 1 to 5, before "The next step".

Otherwise the hub orders (`hub.core_pull_order`), per pull request, head and session at most once per `REPEAT_AFTER`
("Again" below; `gave_up`, `waits` and `no_task` once per head, the unique index `core_pull_order_once`):

- **notice** - the newest main session of the open task has ended its turn (`idle`, `suspended`): the device hands
  the notice to it (`agent_hub.notices.pull`), which starts its next turn;
- **start** - the task is closed, or its newest main session ended (`stopped`, `failed`; not `stopping`), or it has
  none: the hub starts a new main session (`prompts.OPEN_PULL_REASON`, reopening a closed task as a person's prompt
  does), and the notice goes to that session once its start ended its turn. The close of the task does not hold it
  back: a person who no longer wants the pull request closes it. A person's stop of an open task does ("Stopped").
- **gave_up** - a session the hub started for this head ended again without a new head: the hub records it once per
  head (audit `pr.unattended` `gave_up`), and the task's attention shows it to its owner as every failed session does.
  A new head starts the rule anew.

**Again** (the owner's order of 2026-12-19: every open pull request has a session that really works on it). The guard
does not stop after one try: a notice goes to the same session again once its newest notice or start of this head was
handed at least `REPEAT_AFTER` ago, and a task whose sessions keep ending gets a new start whenever the newest start of
this head is at least `REPEAT_AFTER` old. The time counts from the hand-over, whenever the order was made: a device that
fetches a notice late brings the next one no sooner. Rules 1 to 6 still hold first, and "The next step" and "The limit".

**Own pull requests** (ADR-1517 section 10; `Pull.own`). "Waiting", "Stopped", "The next step", "The limit" and "A
silent device" hold only for a pull request the platform's App opened (`agent_hub.dfx_app.display.app`), or the
confirmed own GitHub account of a merge owner of the organization: the audited setting `hub.org_merge_owner` an admin
changes (`agent_hub.automerge.owners.AUTHOR`), never a list in the code. One of any other author keeps rules 1 to 6 and
"Again" alone, and so does one of an account nobody confirmed.

**Waiting** (section 10). The main session ended its turn and goes on by itself at a known time: it waits for model
quota, for GitHub's quota or for the repetition of a turn a model error ended (`_NEWEST`). The attention record names
that wait and its end, and the guard orders nothing until then. A session suspended for model quota without a known end
is left alone as well while the attention record of its task names that wait (`_PAUSED`).

**Stopped** (section 10). A person stopped the newest main session of an open task or interrupted its last turn
(`agent_hub.sessions.failover.held`): the guard orders nothing until that person's next prompt, which starts a turn.

**The next step** (section 10; `agent_hub.openpulls.wakes`). Before an order the guard reads who acts next on the pull
request. When only a person can, it orders nothing: the attention record names the person's merge. While something runs
for it or the hub leads it, it orders nothing either, for at most `REPEAT_AFTER`: a check run counts from its own start,
everything else from the first pass that saw exactly this wait at this head (`wakes.seen`, `wakes.began`), and what runs
longer counts as lost. While the stored next step is outdated it orders nothing as well, for at most `GUARD_AFTER`
(`wakes.unread`). Else the order keeps the step, and its notice names it.

**A conflict that was told** (section 14; `_conflict_told`). A conflict has a prompt of its own: the order of auto-fix
(ADR-1088) or the notice of the conflict watch (ADR-608), one per pull request and head until GitHub names it clean. For
an own pull request whose next step is the conflict that prompt is the first notice: the guard orders none beside it,
and its own one follows `REPEAT_AFTER` after the prompt reached the task (or was ordered, when no device took it). A
conflict nobody was told of yet has `GUARD_AFTER` for its prompt. No push to the base moves either time. A notice no
device took yet is kept back just so once the task got such a prompt after it was made (`on_offer`). Where the guard's
notice came first, since the session rested when GitHub named the conflict, it is the conflict's own prompt: the watch
counts it as told and gives none beside it (`agent_hub.contexts.watch`, "Once per conflict").

**One notice for the conflicts of a task** (section 14; `_with_others`). The notice of a conflict also orders, in the
same transaction and by the same rules, the notices of the task's other own pull requests whose next step is the
conflict and that are due as well, at most `OTHERS_MAX`; the device gets them as one prompt that names all
(`agent_hub.notices.pull`). One that becomes due less than `REPEAT_AFTER` after the session was handed such a prompt
waits for the next one, so a task with many conflicts is told of them once an hour, not once per pull request. The
others are read before the audit lock, as the pull request of the pass is (`_others_due`); under it the guard asks only
what another holder of that lock may have changed meanwhile. A conflict outside the core repositories the guard cannot
name, since the hub knows its link sealed. A task that has one as well gets one prompt all the same: the conflict watch
names both kinds in its reminder, and the guard waits for that one, at most `GUARD_AFTER` beyond the time it is due
(`contexts.watch.guard_waits`). It counts the reminder as its own notice of each pull request it named (`reminded`), and
orders none of a conflict within `REPEAT_AFTER` after any reminder the task took.

**The limit** (section 10). `wakes.MAX_WAKES` notices and starts per state and `wakes.MAX_TOTAL` over all steps; then
the order `limit` once, audited `pr.unattended` with that step, and the attention record of the task shows it to a
person; a closed task is opened again for that, without a session, since a closed one shows nothing. Only orders of this
rule count: each keeps its open step, or `wakes.UNKNOWN`, and an order without either is older. Another open step
starts the wakes of a state anew, work the task pushed or a new input of a person all of them. A refused row the session
was not told of and the first order of a head whose Review 2 names another model are given beyond the limit, each once,
and count. They are beyond the limit alone: while a person has the next step or something runs, they wait as every other
order does (`_holds`).

**Retired** (section 10; `wakes.offer`). An order no device took yet may no longer hold: its step was done meanwhile,
something runs, a person has the next step. Each pass asks that again for the orders of the resting session, and retires
one that no longer holds (`retired_at`, audited `pr.unattended` `retired`); then it decides as if the order had never
been made, so the step that is open now gets a notice of its own. The same happens to an order of a resting session when
the pass leaves the task alone for a subagent or an operation (rule 3), for the hub's own base merge (rule 6) or for a
person's stop ("Stopped"). A retired notice is listed no more and woke nobody: it counts neither for the limit nor as
told. A session the hub started counts as before, since it ran. A device that had taken the notice just before reports
it delivered all the same, and it counts from then on. An order belongs to the task it was made for: a pass judges the
orders of the responsible task alone, and what it orders next asks only what that task and its sessions were given. When
another task becomes responsible at the same head, the pass retires the orders nobody took yet of the former one, also
while the new one works and for a pull request of any author, and records each on the former task (`_retire_former`).
One transaction retires at most `FORMER_LIMIT` of them, since it holds the global audit lock; while more are left the
step is `busy` and orders nothing, and the next one goes on, so a replacement follows only the last of them.
A hub from before #4958, which may serve devices during a deployment, does not read `retired_at` and finds the orders of
a device by their session alone. So an order this guard retires keeps its session in `retired_session` instead of
`session_id`, until such a report moves it back. A guard from #4958 up to #5420 sets `retired_at` alone: such a hub
lists its retired orders still, and no later pass moves their session (ADR-1517 section 10, "A hub from before the
retirement", names the pairs of releases).

**Told again** (rule E-105; `_told_again`). A notice may be kept back for a moment when its device asks after the hint
of the order (`wakes.WITHHELD`), and the end of that moment makes no new order. So each decision that finds the notice
of an own pull request on offer and not taken names the device again (`Step.device`): the event or the deadline that
ends the wait brings the notice to the session, not the device's next look by itself. It names none while the notice is
kept back. Nothing is written for it, so a restart or another hub loses nothing, and a device that took the notice
already only asks once more.

**A silent device** (section 10). A notice the session's device did not take within `REPEAT_AFTER` woke nobody, so it
does not count, and it says nothing about the agent: the order `unheard` once per silence, audited `pr.unattended`,
keeps since when the device is silent, and the attention record says that it is unknown whether the agent works. The
silence begins with the latest of the first notice (of any head) the device did not take since it last took one, the end
of the session's own wait and the end of its last turn, so a turn of the session ends it, and a device that is silent
again after it is recorded again. A notice of a closed pull request is not on offer, so the silence begins at the
earliest when the pull request was opened again (`wakes.reopened`). A notice of a new head is on offer for `GUARD_AFTER`
first, since its device may take it at once. The time a wait kept it back does not count, and the times before, between
and after such waits count together (`wakes.Known.free`). The notice stays listed while it holds, and once it was handed
the next wake follows as before. A retired one counts for the silence only when it was on offer for `GUARD_AFTER`.
While the hub leads the pull request its notices are not listed, so no device could take one: the silence begins at the
earliest at the end of that lead (`_lead_ended`), of the task itself or of another task it was driven for, when the mode
went off or the task was closed. Limit: no row keeps when a hand-back or a head without a change ended a lead, nor the
end of a lead before the mode went on again, so the silence may then begin before that end.

**Counted** (the same order: a real blocker is commented and counted, never kept silent). A pull request rule 1 leaves
alone (a person-wait) gets the order `waits`, and
one without a responsible task the order `no_task`, once per head, each audited `pr.unattended` with its step - on the
task, or on the pull request's row when it has none - so the audit counts them (`list_audit` by action).

**Never paused** (`works_on_open_pull`). While the switch `open_pull_guard` is on, the quota pause of ADR-1148 never
holds the main session of a task that works on an open pull request waiting for no person, and an open hold of it ends
with the cause `open_pull` (`agent_hub.urgency.rule.judge`): a held session waits with its prompts and the guard's
notices until the hold ends, which is exactly the standstill this guard prevents.

Each order is audited `pr.unattended {pull_id, number, step, next_step}` on the task, with the hub as actor (`pull_id`
the hub's row of the pull request).

**Records** (docs/platform/pull-request-records.md, "Closing and notice records"; `agent_hub.records.hub_records`).
While the switches `pull_records` and `pull_records_notice` are on (`step`'s `records`), each order and each count
`waits` also writes the hub's `notice` record of the head in its transaction, one statement: code `told`, `started`,
`gave_up` or `waits_for_person` (with the login of the wait when it has a login's form), and `review2_model` for an
order that names one (`NOTICE_CODES`). A pull request without a responsible task (`no_task`) gets no record, since a
record belongs to a workgroup. Rule 1 reads the wait, never a record.

**Review 2 of another model** (ADR-1882 decision 8, amendment of 2026-12-21; `review2_due`). A head whose Review 2 was
run with another model than the one the hub decides for its base now is refused at the merge, but a task that finished
its reviews is idle or ended and learnt it only from that refusal, so its pull request stood open without a word. The
guard reads it from the hub's own rows: the base names a preferred Review 2 model and the hub decides it now
(`agent_hub.automerge.rules.policy.decide`, from the release's acceptance), and the Review 2 record of the current head
the merge gate counts - the newest valid one of the pull request's author (`hub.core_review`, run 2), as the guard
selects it - does not block the merge (no defect, or defects whose stored `blocks_merge` is false) and names
another model, read by the reader: the gate refuses such a head with `review2_model`, since it checks the model of a
clearing record before its defects; a head whose counted Review 2 it accepts is never ordered so. Review 1 is not read
(the head needs a new Review 2 whatever it says). Limits, from what the hub stores: the hub keeps no commits or changed
files of a pull request, so a Review 2 of an earlier head the gate still counts over Markdown-only commits, and an
`n_a` Review 2 of a Markdown-only pull request (which the reader stores as `invalid`), are no ground; such a head is
refused at the merge without this notice, and the guard's hourly notice still reaches its task. Then, after rules 1
to 5 and once per pull request, head and task, it orders at once - without waiting for `REPEAT_AFTER` after an earlier
order of the head - a `notice` to the session whose turn has ended (unless a notice of the head still waits for it
undelivered) or a `start` of a new main session of a task that is closed or whose session ended, also after a
`gave_up` of the head. The order keeps the
model in `review2_model`, which is the mark of that once, and its notice names the model Review 2 must run with
(`agent_hub.notices.pull.text`); the repeats of rule "Again" name it as well while the head stays so. It reads only
stored rows, so the pass that follows a release that changes the decision, and every pass after it, finds the pull
requests already in that state; a record whose model is unread (`model_read` false) is no ground, and an open task in
the working mode `coordinator` stays its hub's (rule 2), unless it handed this pull request back. For an own pull
request the notice names first what comes before Review 2 (`wakes.BEFORE_REVIEW2`), and while such a step runs ("The
next step") this order waits as every other one.

**Refused rows** (ADR-3374). While the hub refuses a row of the test runs the pull request ignores (`Pull.refused`, from
the kept facts of exactly the head, `agent_hub.automerge.ignores.refused`), nothing merges the head and no check of
GitHub is red for it, so its session would wait for a merge that never comes. Each order keeps which rows were refused
when it was made (`hub.core_pull_order.refused`, `ignores.marks`). A row that no order of the head to a main session
whose turn has ended had is told at once: the notice waits neither for `GUARD_AFTER` (rule 4) nor for `REPEAT_AFTER`,
and a head the supervision woke a session for (rule 5) gets it as well, since that wake did not name the row. Only a
notice that still waits undelivered gets no second one: it names the rows as they are when it is handed, and with the
device's report its order keeps exactly those (`agent_hub.notices.pull`), so a row refused meanwhile is not told twice
and one refused after the hand-over is told. A closed task, or one whose
session ended, gets its new session for such a row without waiting for `REPEAT_AFTER`, also at a head the supervision
woke a session for; `GUARD_AFTER` holds there, since the hub's other restarts come first and a person who closed the
task may still close the pull request (rule 4). A notice whose session ended before it was handed told nobody: its rows
still count as not told. So each row is told at once exactly one time per head and task; every other rule holds, and the
later notices follow "Again".

**Left by the hub** (`_left_by_hub`). When the working mode `coordinator` of a task goes off - a person switched it off,
its chooser left, or the setting of the workgroup went off (`agent_hub.coordinator.withdraw`) -, its session still
believes that the hub orders the next step. The first order of each pull request the machine drove for the task (its
kept driver state names it) therefore waits neither for `GUARD_AFTER` nor for `REPEAT_AFTER`, also at a head the
supervision woke a session for (rule 5): a session whose turn has ended is told at once that it leads the pull request
itself (`agent_hub.notices.pull`). A task that is closed or whose session ended gets its new session without waiting for
`REPEAT_AFTER`; `GUARD_AFTER` holds there. An order made or handed since the mode went off ends that, so it is once per
pull request and switch-off, and rule 3 still holds first: work that runs, a review of a delivered job for example, ends
before the notice comes. So does rule 2: while the hub drives the pull request for another task, nobody is told, and the
word is still owed once that task leaves the mode or is closed. Neither waits for a sweep: each of these ends - of the
mode, of a turn, of the last operation, of another task that drove the pull request - notes its task
(`agent_hub.coordinator.noted`), and the job `coordinator.step` decides exactly the pull requests the word is still owed
for because of it (`owed`, `jobs.owed`), within a second. An order that was no order while the hub drove for another
task is still undelivered then, so its device is told of it again. For an own pull request the notice to a resting
session is given beyond "The next step" and "The limit", other than one of a refused row, and it counts. It does not
wait for an outdated stored step either (the switch-off itself changes that step); its notice then names none. For the
same reason it is not retired while its task is the responsible one, and stays on offer whoever has the step
(`_word`, `on_offer`), so its device is told of it again also while something runs ("Told again"). Only one that names
another model for Review 2 than the head needs now is on offer no more, so every pass retires it first, also one that
came with a start (`_retire_words`). Once another task is responsible it is retired as every other order ("Retired").
In both cases it told nobody, and the word is still owed. A new session never believed that the hub leads, so its start
is only due without the hour: "The next step", an outdated one too, and "The limit" hold for it as for every start. No
first order waits for rule 6. "Waiting" and "Stopped" hold first.

**Locks.** First comes the turn of the pull request (`_turn`), before anything is read: an advisory lock of the
transaction, tried and never waited for. Two hubs of a deployment can decide one pull request at once; without it the
pass that read first could write its older wait over the newer one. The other one answers `busy` and decides on its next
pass. The row `hub.core_pull_wait` of an own pull request, which only the guard writes (`wakes.seen`),
comes before every lock below and is held until the transaction ends. A notice or start writes it once more at the end
(`wakes.ordered`), under the turn as well, so no other transaction holds it then. It names
the pull request without a foreign key, so writing it takes no lock on `hub.core_pull`: the registration of a
review record takes the audit lock first and then that row (`agent_hub.pulls.records.PULL`). Where the pass may order
the notice of a conflict, the turns of the task's other conflicts come next, and their lock of the supervision (below),
each tried and never waited for (`_others_due`). The global audit lock follows and is waited for, since the order is
audited. That wait, and every other one of a step, is bounded, and a refused one comes first in a pass that follows
soon (`jobs.sweep`, `agent_hub.jobs.turns`). The task's prompt lock
comes after it, so that no writer of a prompt waits behind that wait, and is only tried (`tasks.service.PROMPT_LOCK`),
then the task row without waiting (`watch._task_free`): a pull request whose task another writer holds is decided by
the next pass (ADR-1191 section 3; one still owed after an event is tried again after
`agent_hub.coordinator.jobs.HELD_S`). While the switch `pull_supervision` is on, the lock of
the pull request follows, tried as well (`agent_hub.supervision.facts.pull_lock`, keyed by its row), and rule 5 reads
the supervision's rows only under it. The supervision takes the same lock of every pull request of the task it decides
before it reads the guard's orders (`agent_hub.supervision.store.step`): of two sweeps that decide one pull request at
once, for the same task or for two, one skips it and decides on its next pass, after the other committed its row or its
order, so they never both wake a session for one head at once (ADR-1490 section 5); one after the other they do only
for a refused row ("Refused rows").
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import personwaits
from agent_hub.attention.derive import CREDIT_EMPTY, MODEL_QUOTA, QUOTA_CHOICE, QUOTA_WAIT, SUSPENDED, URGENCY_HOLD
from agent_hub.audit.chain import AuditRow, append_audit, append_audits, hold, wait_audit_lock
from agent_hub.automerge import ignores, owners
from agent_hub.contexts import watch
from agent_hub.coordinator import store as coordinator
from agent_hub.crypto.ids import uuid7
from agent_hub.dfx_app import display
from agent_hub.merging import basetake
from agent_hub.pulls import review_source, tasks
from agent_hub.records import hub_records, kinds
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Decision
from agent_hub.sessions import failover, rows
from agent_hub.sessions.derive import CLOSED, IDLE, STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import create_main_session
from agent_hub.sessions.prompts import OPEN_PULL_REASON
from agent_hub.sessions.taskstate import HUB, TaskRow, audit_row, lock_task, read_tasks, write_state
from agent_hub.supervision.facts import HEAD_ROLES, pull_lock
from agent_hub.tasks.completion import RUNNING

from . import wakes

Connection = psycopg.Connection[Any]
AUDIT = "pr.unattended"
GUARD_AFTER = wakes.GUARD_AFTER
"""How long a main session's turn or the session itself may have ended before the hub acts (rule 4)."""
TURN_ENDED = ("idle", "suspended")
ENDED = ("stopped", "failed")
PENDING_OPERATIONS = ("accepted", "executing")
COORDINATOR = "coordinator"
FIRST = (UUID(int=0), 0)
"""The position before every pull request (`candidates`)."""
NOTICE, START, GAVE_UP = "notice", "start", "gave_up"
BUSY = "busy"
"""The kind of a step that decided nothing and is repeated a moment later: another writer holds the task or the pull
request, or orders of former tasks are left to retire first (`_begin`)."""
WAITS, NO_TASK = "waits", "no_task"
"""The kinds that count a pull request the guard leaves alone (module docstring, "Counted"), once per head."""
RETIRED = "retired"
"""The audited step of an order the guard retired (module docstring, "Retired"); the order keeps its kind."""
REPEAT_AFTER = wakes.REPEAT_AFTER
"""How long after the newest notice or start of a head the guard orders the next one (module docstring, "Again")."""
_OPEN_PULL = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.core_pull p ON p.repo_id = ct.repo_id"
    " AND p.number = ct.number JOIN hub.core_repo r ON r.id = p.repo_id WHERE ct.task_id = %(task)s"
    " AND (ct.source = 'title' OR ct.role = ANY(%(roles)s)) AND p.state = 'open' AND r.unlisted_at IS NULL"
    " AND r.coordinated AND NOT " + personwaits.WAITS + ")"
)
"""The task works on an open pull request of a listed, coordinated core repository that waits for no person: a link
by its title or in a working role (`contexts.watch.WORKING_ROLES`), by the index of `hub.core_pull_task` on the task."""


def works_on_open_pull(connection: Connection, task_id: UUID) -> bool:
    """Whether the task works on an open pull request that waits for no person (`_OPEN_PULL`): the quota pause of
    ADR-1148 never holds its main session while the switch `open_pull_guard` is on (module docstring, "Never paused";
    `agent_hub.urgency.rule.judge`, asked only for a session the rule would otherwise hold)."""
    row = connection.execute(_OPEN_PULL, {"task": task_id, "roles": list(watch.WORKING_ROLES)}).fetchone()
    return bool(row is not None and row[0])


_CANDIDATES = (
    "SELECT p.repo_id, p.number FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND (p.repo_id, p.number) > (%s, %s)"
    " ORDER BY p.repo_id, p.number LIMIT %s"
)
_PULL = (
    "SELECT p.org_id, r.full_name, p.head_sha, "
    + personwaits.WAITS
    + ", p.id, p.base, "
    + personwaits.LOGIN
    + ", CASE WHEN f.head_sha = p.head_sha THEN f.facts -> "
    + ignores.KEPT
    + " END, lower(p.author) = lower(%s) OR "
    + owners.AUTHOR
    + " FROM hub.core_pull p"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s AND p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The open pull request; its last column says whether it is an own one (module docstring, "Own pull requests"): the
App's login opened it, or the confirmed account of a merge owner, looked up by keys (`owners.AUTHOR`)."""
_PAUSED = (
    f"s.state = '{SUSPENDED}' AND s.state_reason = '{MODEL_QUOTA}' AND s.wait_until IS NULL"
    " AND EXISTS (SELECT 1 FROM hub.task_attention a WHERE a.task_id = s.task_id AND a.reason IN ("
    + ", ".join(f"'{reason}'" for _category, reason in (QUOTA_CHOICE, QUOTA_WAIT, CREDIT_EMPTY, URGENCY_HOLD))
    + "))"
)
"""The session is suspended for model quota without a known end, and the attention record names that cause. The
session's reason outlives the wait (`agent_hub.attention.derive.waits`), so alone it would hide a device that does not
go on afterwards."""
_NEWEST = (
    "SELECT s.id, s.state, s.device_id, (SELECT max(t.at) FROM hub.session_transition t WHERE t.session_id = s.id),"
    f" GREATEST(s.wait_until, s.github_wait_until, s.retry_wait_until), coalesce({_PAUSED}, false)"
    " FROM hub.session s WHERE s.task_id = %s AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
)
"""The task's newest main session: its ID, state and device, the time of its newest transition, until when it waits
(module docstring, "Waiting"; `agent_hub.models.outbox`, `session_wait`), and whether it waits without a known end."""
_BUSY = (
    "SELECT EXISTS (SELECT 1 FROM hub.session WHERE task_id = %(task)s AND state = ANY(%(running)s))"
    " OR EXISTS (SELECT 1 FROM hub.operation WHERE task_id = %(task)s AND state = ANY(%(pending)s))"
    " OR (EXISTS (SELECT 1 FROM hub.task_mode m JOIN hub.task t ON t.id = m.task_id WHERE m.task_id = %(task)s"
    " AND m.mode = %(mode)s AND m.state = 'on' AND t.state <> 'closed') AND NOT "
    + coordinator.left_to_task(task="%(task)s", repo="%(repo)s", repo_id="%(repo_id)s", number="%(number)s")
    + ") OR "
    + coordinator.driven_by_other(task="%(task)s", repo="%(repo)s", repo_id="%(repo_id)s", number="%(number)s")
)
"""Rules 2 and 3 (module docstring): an open task in the working mode `coordinator` is left to its hub unless the hub
gives this pull request no job (`agent_hub.coordinator.store.left_to_task`), and so is any task while the hub drives the
pull request for another one (`driven_by_other`)."""


def _drove(*, repo: str, number: str, key: str) -> str:
    """The SQL condition that the driver state of the row `m` of `hub.task_mode` names the pull request `number` of the
    repository named `repo` (its key `key` there, `coordinator.store.key_of`; SQL expressions of the outer query), so
    the machine drove it for the row's task."""
    return (
        f"((m.driver_state ->> 'repo' = {repo} AND m.driver_state ->> 'number' = {number}::text)"
        f" OR m.driver_state -> '{coordinator.OTHERS}' -> {key} IS NOT NULL)"
    )


def _told_nobody(order: str) -> str:
    """The SQL condition that the order `order` (an alias of `hub.core_pull_order`) was retired before a device took it:
    its session never got the word. Also a start, which `wakes.gone` leaves out since its session ran."""
    return f"({order}.retired_at IS NOT NULL AND {order}.delivered_at IS NULL)"


def _left(*, repo: str, repo_id: str, number: str, key: str) -> str:
    """The SQL condition that the mode `coordinator` of the row `m` of `hub.task_mode` went off while the machine drove
    the pull request `(repo_id, number)` for its task (`_drove`), and that no notice or start of the pull request was
    ordered or handed since (module docstring, "Left by the hub"), other than a retired one that told nobody
    (`_told_nobody`); by the index `core_pull_order_head`."""
    return (
        f"m.mode = %(mode)s AND m.state = 'off' AND {_drove(repo=repo, number=number, key=key)}"
        f" AND NOT EXISTS (SELECT 1 FROM hub.core_pull_order o WHERE o.repo_id = {repo_id} AND o.number = {number}"
        " AND o.kind = ANY(%(kinds)s) AND (o.ordered_at >= m.changed_at OR o.delivered_at >= m.changed_at)"
        f" AND NOT {_told_nobody('o')})"
    )


def _word(*, order: str, repo: str, started: bool = False) -> str:
    """The SQL condition that the row `order` of `hub.core_pull_order` carries the word to a resting session that the
    hub stopped leading (module docstring, "Left by the hub"): the first notice or start of its pull request since the
    mode `coordinator` of its task went off while the machine drove it (`_left`, whose end this order is), when it is
    a notice, with `started` also when it is a start; `repo` the SQL expression of the repository's name. By the primary
    key of `hub.task_mode` and the index `core_pull_order_head`."""
    kinds = f"'{NOTICE}', '{START}'" if started else f"'{NOTICE}'"
    return (
        f"({order}.kind IN ({kinds}) AND EXISTS (SELECT 1 FROM hub.task_mode m WHERE m.task_id = {order}.task_id"
        f" AND m.mode = '{COORDINATOR}' AND m.state = 'off' AND ((m.driver_state ->> 'repo' = {repo}"
        f" AND m.driver_state ->> 'number' = {order}.number::text)"
        f" OR m.driver_state -> '{coordinator.OTHERS}' -> ({repo} || '#' || {order}.number) IS NOT NULL)"
        f" AND {order}.ordered_at >= m.changed_at AND NOT EXISTS (SELECT 1 FROM hub.core_pull_order x"
        f" WHERE x.repo_id = {order}.repo_id AND x.number = {order}.number AND x.kind IN ('{NOTICE}', '{START}')"
        f" AND x.id <> {order}.id AND NOT {_told_nobody('x')} AND ((x.ordered_at >= m.changed_at"
        f" AND (x.ordered_at, x.id) < ({order}.ordered_at, {order}.id))"
        f" OR (x.delivered_at >= m.changed_at AND x.delivered_at <= {order}.ordered_at)))))"
    )


_LEFT_BY_HUB = (
    "SELECT EXISTS (SELECT 1 FROM hub.task_mode m WHERE m.task_id = %(task)s AND "
    + _left(repo="%(repo)s", repo_id="%(repo_id)s", number="%(number)s", key="%(key)s::text")
    + ")"
)
"""The hub stopped leading the pull request for the task and nobody was told since (`_left`), by the primary key of
`hub.task_mode`."""
_LEAD_ENDED = (
    "SELECT max(CASE WHEN m.state = 'off' THEN LEAST(m.changed_at, t.closed_at) ELSE t.closed_at END)"
    " FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id"
    " JOIN hub.task_mode m ON m.task_id = ct.task_id AND m.mode = %(mode)s"
    " WHERE ct.repo_id = %(repo_id)s AND ct.number = %(number)s AND (ct.role = 'created' OR ct.source = 'title')"
    " AND (m.state = 'off' OR t.state = 'closed') AND "
    + _drove(repo="%(repo)s", number="%(number)s", key="%(key)s::text")
)
"""When the hub last stopped driving the pull request for one of its tasks: the mode went off or the task was closed,
whichever came first (an open task has no `closed_at`, which `LEAST` leaves out). By the links by which the machine
drives it (the index `core_pull_task_pull`) and the primary keys of their tasks and modes."""
_OF_TASKS = (
    " FROM hub.core_pull_task nt JOIN hub.core_pull p ON p.repo_id = nt.repo_id AND p.number = nt.number"
    " AND p.state = 'open' JOIN hub.core_repo r ON r.id = p.repo_id AND r.unlisted_at IS NULL AND r.coordinated"
    " AND r.full_name IS NOT NULL"
)
"""The open pull requests of listed, coordinated repositories the tasks `tasks` are linked to (`_BY_LINK`)."""
_BY_LINK = " WHERE nt.task_id = ANY(%(tasks)s::uuid[]) AND (nt.role = 'created' OR nt.source = 'title')"
"""The links by which the machine drives a pull request (`coordinator.store._TASK_LINK`), by the index of
`hub.core_pull_task` on the task."""
_OWED = (
    "SELECT DISTINCT p.repo_id, p.number, nt.task_id"
    + _OF_TASKS
    + " JOIN hub.core_pull_task ct ON ct.repo_id = p.repo_id AND ct.number = p.number"
    " AND (ct.role = 'created' OR ct.source = 'title') JOIN hub.task_mode m ON m.task_id = ct.task_id"
    + _BY_LINK
    + " AND "
    + _left(repo="r.full_name", repo_id="p.repo_id", number="p.number", key="(r.full_name || '#' || p.number)")
    + " ORDER BY p.repo_id, p.number, nt.task_id"
)
"""The pull requests of the tasks the hub stopped leading, for one of them or for another task of the pull request, and
nobody was told of since (`_left`), each with the task that names it (`owed`)."""
_UNHANDED = (
    "SELECT DISTINCT s.device_id"
    + _OF_TASKS
    + " JOIN hub.core_pull_order w ON w.repo_id = p.repo_id AND w.number = p.number AND w.head_sha = p.head_sha"
    " AND w.kind = ANY(%(kinds)s) AND w.delivered_at IS NULL JOIN hub.session s ON s.id = w.session_id"
    " AND s.state = ANY(%(rests)s) AND s.device_id IS NOT NULL"
    " JOIN hub.task_mode m ON m.task_id = w.task_id AND m.mode = %(mode)s AND m.state = 'off'"
    + _BY_LINK
    + " AND NOT "
    + coordinator.driven_by_other(task="w.task_id", repo="r.full_name", repo_id="p.repo_id", number="p.number")
)
"""The devices of the resting sessions that have not got an order of those pull requests yet, though the hub drives them
for no other task (any more): the order was no order while it did (`agent_hub.notices.pull`)."""
_SUPERVISED = (
    "SELECT EXISTS (SELECT 1 FROM hub.task_supervision s WHERE s.task_id IN (SELECT ct.task_id FROM hub.core_pull_task"
    " ct WHERE ct.repo_id = %s AND ct.number = %s AND ct.role = ANY(%s)) AND s.event IN ('woken', 'escalated')"
    " AND s.heads @> %s)"
)
"""Rule 5: a wake or an escalation of the supervision of any task naming the pull request's row at its head. The
supervision names a pull request only for a task with a link that moved its head (`supervision.facts.HEAD_ROLES`), and
the hub deletes no link (E-66), so the tasks of those links (by the index `core_pull_task_pull`) are every task such a
row can belong to, and their rows are read by the index `task_supervision_task`: no index over `heads` is needed."""


@dataclass(frozen=True)
class Pull:
    """An open pull request of a core repository with its responsible task (module docstring)."""

    repo_id: UUID
    number: int
    org_id: UUID
    repo: str
    head_sha: str
    waits: bool
    """Whether the pull request waits for a person (rule 1)."""
    task_id: UUID | None
    pull_id: UUID
    """The hub's row of the pull request (`hub.core_pull.id`), which the audit names."""
    base: str = ""
    """The base branch, whose Review 2 model the hub decides (module docstring, "Review 2 of another model")."""
    waits_login: str | None = None
    """The login the wait names, None where the hub keeps none (`agent_hub.personwaits`)."""
    records: str = kinds.OFF
    """The level of the records (`agent_hub.records.kinds.level`): from `STORE` on, each order and count of the
    pull request writes its notice record (module docstring, "Records")."""
    decides: bool = False
    """Whether the switch `records_decide` is on: the Review 2 of the head is then a review record, a comment otherwise
    (`_REVIEW2`, `review_source.row`)."""
    refused: tuple[tuple[str, str], ...] = ()
    """The rows of the test runs the head may not ignore, with their reasons (module docstring, "Refused rows")."""
    own: bool = False
    """Whether the platform's App or a merge owner's own account opened it (module docstring, "Own pull requests")."""
    known: wakes.Known | None = None
    """The stored next step of an own pull request, dated by this pass (`wakes.seen`), None for one of others."""
    supervision: bool = False
    """Whether the switch `pull_supervision` is on, for the other pull requests of a notice (`_with_others`)."""


NOTICE_CODES = {"notice": "told", "start": "started", "gave_up": "gave_up", "waits": "waits_for_person"}
"""The code of the notice record of each order and count (`agent_hub.records.lists.HUB_NOTICE_CODES`); `no_task` has
none (module docstring, "Records")."""


def _notice_record(
    connection: Connection, pull: Pull, kind: str, now: datetime, *, review2_model: str | None = None
) -> None:
    """The hub's notice record of an order or count `kind` of the pull request's head, in its transaction (module
    docstring, "Records"); nothing while the records are off or without a responsible task."""
    if pull.records == kinds.OFF or pull.task_id is None or kind not in NOTICE_CODES:
        return
    codes = [NOTICE_CODES[kind], *(["review2_model"] if review2_model is not None else [])]
    login = pull.waits_login if kind == WAITS else None
    valid = login is not None and hub_records.LOGIN_RE.fullmatch(login) is not None
    hub_records.notice(
        connection,
        task=pull.task_id,
        repo=pull.repo_id,
        number=pull.number,
        head=pull.head_sha,
        codes=codes,
        at=now,
        login=login if valid else None,
    )


@dataclass(frozen=True)
class Step:
    """What the rule decided for one pull request: `kind` one of `left` (rules 1 to 6, or nothing to decide),
    `busy` (`BUSY`), `told` (ordered before), `notice`, `start`, `gave_up`, `limit` or `unheard`;
    `device` the device to tell of a notice, a new one or one it did not take yet (the hint `notice_now`), `why` the
    rule that left it alone."""

    kind: str
    device: UUID | None = None
    why: str | None = None
    recorded: str | None = None
    """The kind of the count this step recorded (`waits`, `no_task`), None when it recorded none."""
    due: datetime | None = field(default=None, compare=False)
    """From when on the rule may answer otherwise without an event, None where only an event changes it
    (`agent_hub.openpulls.noted`, "Deadlines")."""


def candidates(connection: Connection, limit: int, after: tuple[UUID, int] = FIRST) -> list[tuple[UUID, int]]:
    """At most `limit` open pull requests of listed core repositories after the position `after`, in the order of
    their repository and number (`jobs.sweep` goes on after the last one of the pass before)."""
    rows = connection.execute(_CANDIDATES, (after[0], after[1], limit)).fetchall()
    return [(cast(UUID, row[0]), int(row[1])) for row in rows]


def owed(connection: Connection, task_ids: Collection[UUID]) -> tuple[dict[tuple[UUID, int], set[UUID]], list[UUID]]:
    """What the guard owes because of the tasks `task_ids`, whose turn, last operation, mode or life ended (module
    docstring, "Left by the hub"): the pull requests to decide now, each with those of the tasks that name it (`_OWED`),
    and the devices to tell of an order that waited until the hub drove its pull request for nobody else
    (`_UNHANDED`)."""
    named = {"tasks": sorted(task_ids), "mode": COORDINATOR, "kinds": [NOTICE, START], "rests": list(TURN_ENDED)}
    found: dict[tuple[UUID, int], set[UUID]] = {}
    for repo_id, number, task_id in connection.execute(_OWED, named).fetchall():
        found.setdefault((repo_id, int(number)), set()).add(task_id)
    return found, [cast(UUID, row[0]) for row in connection.execute(_UNHANDED, named).fetchall()]


def read_pull(connection: Connection, repo_id: UUID, number: int) -> Pull | None:
    """The open pull request with its responsible task (module docstring), None when it is no longer open or its
    repository is no longer listed."""
    row = connection.execute(_PULL, (f"{display.app()[1]}[bot]", repo_id, number)).fetchone()
    if row is None:
        return None
    found = tasks.responsible(connection, row[0], [(repo_id, number)]).get((repo_id, number))
    task_id = None if found is None else UUID(found["task_id"])
    login = None if row[6] is None else str(row[6])
    place = (repo_id, number, row[0], str(row[1]), str(row[2]))
    refused = ignores.refused(row[7])
    own = row[8] is True
    return Pull(*place, row[3] is True, task_id, row[4], str(row[5]), waits_login=login, refused=refused, own=own)


_REVIEW2 = {
    records: "SELECT v.result, v.model, v.model_read, v.blocks_merge FROM hub.core_review v JOIN hub.core_pull p"
    " ON p.repo_id = v.repo_id AND p.number = v.number WHERE v.repo_id = %s AND v.number = %s AND v.head_sha = %s"
    f" AND v.run = 2 AND v.result <> 'invalid' AND v.author = p.author AND {review_source.row(records)}"
    " ORDER BY v.at DESC, v.comment_id DESC, v.id DESC LIMIT 1"
    for records in (False, True)
}
"""The Review 2 record of the head the merge gate counts: the newest valid one of the pull request's author, as the
guard selects the second run (`automerge.rules.guard_copy._second_run_selection`: only the author's comments, an
invalid record skipped for an older valid one), of the source the switch `records_decide` names (`Pull.decides`): a
review record while on, a comment while off; by the index of `hub.core_review` on repository, number and time."""
_TOLD_REVIEW2 = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_order o WHERE o.repo_id = %s AND o.number = %s AND o.head_sha = %s"
    f" AND o.kind = ANY(%s) AND o.review2_model IS NOT NULL AND o.task_id = %s AND NOT {wakes.gone('o')})"
)
"""An order of the head told a session of the task of Review 2 of another model already (by the index
`core_pull_order_head`), which a retired notice did not."""


def decided_preferred(repo: str, base: str) -> str | None:
    """The preferred Review 2 model of the base while the hub decides it now (ADR-1882, `policy.decide`), None where
    the base names none, the hub decides the base's own model or the policy does not serve the repository or load."""
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    try:
        loaded = policy.load()
    except ValueError:
        return None
    rule = loaded.rule.base(base) if loaded.serves(repo) else None
    if rule is None or rule.review2_preferred is None:
        return None
    return rule.review2_preferred if policy.decide(rule)[0] == rule.review2_preferred else None


def review2_due(connection: Connection, pull: Pull) -> str | None:
    """The model a new Review 2 of the pull request's head must run with, None while none is due (module docstring,
    "Review 2 of another model"): when the merge gate refuses the head's own Review 2 for its model
    (`automerge.rules.review._counted`, which checks the model of a clearing record before its defects) - the hub
    decides the base's preferred model, and the Review 2 record the gate counts at the head (`_REVIEW2`) does not
    block the merge (no defect, or defects whose stored `blocks_merge` is false) and names another model, read by the
    reader. A counted record that blocks is the gate's `review2_defects` (fixed first, then a new Review 2), one of the
    decided model passes, and a record whose model, or for defects whose flag, is not stored yet is no ground until
    the reader wrote it. Review 1 is not read: the head needs a new Review 2 whatever Review 1 says. The limits of the
    module docstring hold (a Review 2 of an earlier head, an `n_a` one)."""
    model = decided_preferred(pull.repo, pull.base)
    if model is None:
        return None
    row = connection.execute(_REVIEW2[pull.decides], (pull.repo_id, pull.number, pull.head_sha)).fetchone()
    if row is None:
        return None
    result, named, read, blocks = row
    # a valid record without defects always clears (`guard_copy._second_run_merge_signal`); one with defects clears
    # only with its stored flag false
    clears = result == "no_defect" or blocks is False
    if not (read and clears and named != model):
        return None
    # ADR-1882 amendment of 2026-12-23: a Review 2 of the base's model counts for a pull request whose task fell back,
    # so such a head is not due (read only for a record of another model)
    if _fallback_counts(connection, pull, named):
        return None
    # ADR-1882 second amendment of 2026-12-23: a pull request whose task cannot start the preferred model has the base's
    # model decided, so its new Review 2 runs with that (read only for a head that is due)
    return _unstartable(connection, pull) or model


def _unstartable(connection: Connection, pull: Pull) -> str | None:
    """The base's `review2_model` where one of the pull request's tasks cannot start the decided preferred model at all
    (`agent_hub.agents.review2_fallback.unstartable_pulls`), else None."""
    from agent_hub.agents import review2_fallback  # noqa: PLC0415 - the agents package imports the models area
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    try:
        fallback = policy.load().review2_fallback(pull.repo, pull.base)
    except ValueError:
        return None
    if fallback is None:
        return None
    key = (pull.repo_id, pull.number)
    return fallback if review2_fallback.unstartable_pulls(connection, [key]).get(key) == fallback else None


def _fallback_counts(connection: Connection, pull: Pull, named: object) -> bool:
    """Whether the record's model `named` is the base's `review2_model` and a task of the pull request fell back to it
    (`agent_hub.agents.review2_fallback.for_pull`)."""
    from agent_hub.agents import review2_fallback  # noqa: PLC0415 - the agents package imports the models area
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    try:
        fallback = policy.load().review2_fallback(pull.repo, pull.base)
    except ValueError:
        return False
    return (
        fallback is not None and named == fallback and review2_fallback.for_pull(connection, pull.repo_id, pull.number)
    )


def _told_review2(connection: Connection, pull: Pull, task: UUID) -> bool:
    """Whether an order of the head named Review 2 of another model to the task already (once per pull request, head
    and task)."""
    place = (pull.repo_id, pull.number, pull.head_sha, [NOTICE, START], task)
    return bool(cast(tuple[bool], connection.execute(_TOLD_REVIEW2, place).fetchone())[0])


def prompt_lock(connection: Connection, task_id: UUID) -> bool:
    """The task's prompt lock, tried and never waited for (`agent_hub.autofix.wake._prompt_lock`); also the
    coordinator's wake (`agent_hub.coordinator.store.wake`)."""
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415 - the tasks area imports the contexts area

    row = connection.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(task_id)))
    return bool(cast(tuple[bool], row.fetchone())[0])


_NEWEST_ORDER = (
    "SELECT GREATEST(ordered_at, delivered_at), delivered_at IS NOT NULL FROM hub.core_pull_order"
    " WHERE repo_id = %s AND number = %s"
    " AND head_sha = %s AND kind = ANY(%s) AND (%s::uuid IS NULL"
    " OR (session_id = %s::uuid AND (retired_at IS NULL OR delivered_at IS NOT NULL)))"
    " AND (%s::uuid IS NULL OR task_id = %s::uuid) ORDER BY ordered_at DESC, id DESC LIMIT 1"
)
"""The newest order of the given kinds for the pull request's head (and of a given task), by the index
`core_pull_order_head`, with the time its session took it, or of the order while none did ("Again"); of a given session the newest one that was not retired before its device took it (module
docstring, "Retired")."""


def _newest_order(
    connection: Connection,
    pull: Pull,
    kinds: tuple[str, ...],
    session: UUID | None = None,
    *,
    task: UUID | None = None,
) -> tuple[datetime, bool] | None:
    """`(at, delivered)` of the newest order of `kinds` for the pull request's head (and `session` or `task`, when
    given), `at` when its session took it, or when it was ordered while none did; None without one."""
    place = (pull.repo_id, pull.number, pull.head_sha, list(kinds), session, session, task, task)
    found = connection.execute(_NEWEST_ORDER, place).fetchone()
    return None if found is None else (cast(datetime, found[0]), bool(found[1]))


_HAD = (
    "SELECT DISTINCT unnest(refused) FROM hub.core_pull_order WHERE repo_id = %s AND number = %s AND head_sha = %s"
    " AND kind = ANY(%s) AND refused IS NOT NULL AND (kind = 'start' OR delivered_at IS NOT NULL)"
    " AND (%s::uuid IS NULL OR (session_id = %s::uuid AND (retired_at IS NULL OR delivered_at IS NOT NULL)))"
    " AND (%s::uuid IS NULL OR task_id = %s::uuid)"
)
"""The marks of the refused rows the handed notices and the starts of the pull request's head (and of a given session or
task) had, by the index `core_pull_order_head`; a notice that was never handed told nobody, and a retired start not its
own session."""


def _untold(connection: Connection, pull: Pull, session: UUID | None = None, *, task: UUID | None = None) -> bool:
    """Whether the head has a refused row that no handed notice and no start of it (to `session` or for `task`, when
    given) had (module docstring, "Refused rows")."""
    if not pull.refused:
        return False
    place = (pull.repo_id, pull.number, pull.head_sha, [NOTICE, START], session, session, task, task)
    had = {str(row[0]) for row in connection.execute(_HAD, place).fetchall()}
    return not had.issuperset(ignores.marks(pull.refused))


def _ordered(connection: Connection, pull: Pull, kind: str, session: UUID | None = None) -> bool:
    """Whether an order of `kind` exists for the pull request's head (and `session`, when given)."""
    return _newest_order(connection, pull, (kind,), session) is not None


def _due(found: tuple[datetime, bool] | None, now: datetime, *, delivered: bool = False) -> bool:
    """Whether a new order may follow the newest one `found` (module docstring, "Again"): none yet, or it is at least
    `REPEAT_AFTER` old, counted from its hand-over (and, with `delivered`, its notice was handed: an undelivered one is
    still listed)."""
    if found is None:
        return True
    return found[0] <= now - REPEAT_AFTER and (found[1] or not delivered)


def _order(
    connection: Connection,
    pull: Pull,
    task: TaskRow,
    *,
    kind: str,
    session: UUID | None,
    now: datetime,
    review2_model: str | None = None,
    next_step: str | None = None,
    silent_since: datetime | None = None,
    audited: list[AuditRow] | None = None,
) -> None:
    """Store the order and audit it on the task (module docstring), or leave its row to the caller's one append of
    several (`audited`, `_with_others`); `review2_model` the model its notice names for a
    new Review 2 ("Review 2 of another model"), `next_step` the open step ("The next step"), `silent_since` the
    beginning of the silence of an `unheard` ("A silent device"). A notice or start keeps the head's refused rows
    ("Refused rows"). An order of an own pull request whose open step the hub does not know keeps `wakes.UNKNOWN`, which
    marks it as one that counts ("The limit"); its audit row names no step."""
    refused = ignores.marks(pull.refused) if pull.refused and kind in (NOTICE, START) else None
    kept = wakes.UNKNOWN if next_step is None and pull.own and kind != GAVE_UP else next_step
    place = (pull.org_id, pull.repo_id, pull.number, pull.head_sha, task.id)
    connection.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at,"
        " review2_model, refused, next_step, silent_since)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), *place, kind, session, now, review2_model, refused, kept, silent_since),
    )
    if pull.own and kind in (NOTICE, START):
        wakes.ordered(connection, pull.pull_id, now)
    _notice_record(connection, pull, kind, now, review2_model=review2_model)
    detail: dict[str, Any] = {"pull_id": str(pull.pull_id), "number": pull.number, "step": kind}
    if next_step is not None:
        detail["next_step"] = next_step
    row = audit_row(HUB, AUDIT, task, now, detail=detail, session_id=session)
    if audited is None:
        append_audit(connection, row)
    else:
        audited.append(row)


@dataclass(frozen=True)
class Reminded:
    """A core pull request whose conflict a reminder of the conflict watch named, and who took it (`reminded`)."""

    repo_id: UUID
    number: int
    task_id: UUID
    session_id: UUID
    head_sha: str | None
    """The head the reminder was for; None: it names none, which counts as the present one."""


_REMINDED = (
    "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at,"
    " delivered_at, delivered_by, next_step) SELECT k.id, p.org_id, p.repo_id, p.number, p.head_sha, k.task,"
    f" '{NOTICE}', k.session, %(now)s, %(now)s, %(device)s, '{wakes.CONFLICT}'"
    " FROM unnest(%(ids)s::uuid[], %(repos)s::uuid[], %(numbers)s::int[], %(tasks)s::uuid[], %(sessions)s::uuid[],"
    " %(heads)s::text[]) k(id, repo, number, task, session, head)"
    " JOIN hub.core_pull p ON p.repo_id = k.repo AND p.number = k.number"
    " AND p.state = 'open' AND COALESCE(k.head, p.head_sha) = p.head_sha ORDER BY k.id RETURNING id, head_sha,"
    " (SELECT q.id FROM hub.core_pull q WHERE q.repo_id = core_pull_order.repo_id"
    " AND q.number = core_pull_order.number)"
)
"""The orders of `reminded`, each with the head and the hub's row of its pull request; none for a reminder of a head the
pull request left since: it would count as a prompt of the new head, which nobody was told of."""


def reminded(connection: Connection, taken: Sequence[Reminded], device: UUID, now: datetime, *, records: str) -> bool:
    """A session took a reminder of the conflict watch that names these conflicts (module docstring, "One notice for
    the conflicts of a task"): each is a notice of the guard at the head it was for, ordered and handed now, so it
    counts for "Again" and "The limit" while that is the present head, and is none otherwise; audited `pr.unattended` and recorded as every notice is; once for a pull request that
    several links name. In the report's transaction, which holds the audit lock and keeps the rows for its one append;
    whether there was one."""
    orders = {UUID(uuid7()): one for one in dict.fromkeys(taken)}
    if not orders:
        return False
    named = {
        "now": now,
        "device": device,
        "ids": list(orders),
        "repos": [one.repo_id for one in orders.values()],
        "numbers": [one.number for one in orders.values()],
        "tasks": [one.task_id for one in orders.values()],
        "sessions": [one.session_id for one in orders.values()],
        "heads": [one.head_sha for one in orders.values()],
    }
    found = connection.execute(_REMINDED, named).fetchall()
    task_rows = read_tasks(connection, {one.task_id for one in orders.values()})
    for order, head, pull_id in found:
        one = orders[order]
        detail = {"pull_id": str(pull_id), "number": one.number, "step": NOTICE, "next_step": wakes.CONFLICT}
        hold(
            connection,
            audit_row(HUB, AUDIT, task_rows[one.task_id], now, detail=detail, session_id=one.session_id),
        )
        if records != kinds.OFF:
            hub_records.notice(
                connection,
                task=one.task_id,
                repo=one.repo_id,
                number=one.number,
                head=head,
                codes=[NOTICE_CODES[NOTICE]],
                at=now,
            )
    return bool(found)


def _record(connection: Connection, pull: Pull, kind: str, now: datetime) -> Step:
    """Count a pull request the guard leaves alone, once per head (module docstring, "Counted"): `waits` for a
    person-wait, `no_task` for one without a responsible task; audited `pr.unattended` on the task, or on the pull
    request's row when it has none. The step says `left` with the reason, recorded or not."""
    why = "person" if kind == WAITS else "no_task"
    if _ordered(connection, pull, kind):
        return Step("left", why=why)
    inserted = connection.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, NULL, %s) ON CONFLICT (repo_id, number, head_sha, kind)"
        " WHERE kind IN ('gave_up', 'waits', 'no_task') DO NOTHING RETURNING id",
        (uuid7(), pull.org_id, pull.repo_id, pull.number, pull.head_sha, pull.task_id, kind, now),
    ).fetchone()
    if inserted is None:  # a concurrent pass counted this head first (`core_pull_order_once`)
        return Step("left", why=why)
    _notice_record(connection, pull, kind, now)
    detail: dict[str, str | int | bool | None] = {"pull_id": str(pull.pull_id), "number": pull.number, "step": kind}
    target = ("task", str(pull.task_id)) if pull.task_id is not None else ("core_pull", str(pull.pull_id))
    place = None
    if pull.task_id is not None:
        place = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (pull.task_id,)).fetchone()
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            actor_id=None,
            action=AUDIT,
            result="ok",
            org_id=pull.org_id,
            wg_id=None if place is None else place[0],
            task_id=pull.task_id,
            target_kind=target[0],
            target_id=target[1],
            detail=detail,
        ),
    )
    return Step("left", why=why, recorded=kind)


def start_main(
    connection: Connection,
    task: TaskRow,
    now: datetime,
    online_seconds: int,
    effects: Effects,
    *,
    decided: Decision | None = None,
    reason: str = OPEN_PULL_REASON,
) -> UUID:
    """A new main session of the task, placed by the scheduler and created at least one tick after its newest one (as
    `contexts.watch._start`), reopening a closed task as a person's prompt does; also the start of the coordinator's
    wake for a job no session can take (`agent_hub.coordinator.store.wake`, ADR-1417 addendum of 2026-12-21).
    `decided`: the placement the caller decided before it ended the session this one replaces
    (`agent_hub.coordinator.untaken`). After a start without a model access the hub chooses the program it chose itself
    again before the placement (`agent_hub.sessions.rechoice.after_failure`); a session `untaken` replaces had its
    access and was ended as `stalled`, so its program stays. `reason`: why the session starts, one of
    `prompts.RETRY_REASONS`, or `prompts.ROW_REPAIR_REASON` for the first session of a task."""
    from agent_hub.sessions import rechoice  # noqa: PLC0415 - its imports reach this area
    from agent_hub.tasks.service import TICK  # noqa: PLC0415 - the tasks area imports this one

    newest = connection.execute(
        "SELECT max(created_at) FROM hub.session WHERE task_id = %s AND depth = 0", (task.id,)
    ).fetchone()
    at = now if newest is None or newest[0] is None else max(now, cast(datetime, newest[0]) + TICK)
    if decided is None:
        rechoice.after_failure(connection, task, at)
    decision = decided or load.decide(
        connection,
        task.wg_id,
        at,
        online_seconds,
        pin=load.task_pin(connection, task.id),
        owner=task.owner_id,
        task=task.id,
        model=load.task_model(connection, task.id),
    )
    created = UUID(uuid7(int(at.timestamp() * 1000)))
    reopen = task.state == CLOSED
    create_main_session(
        connection, task, created, decision, at, actor=HUB, effects=effects, reason=reason, reopen=reopen
    )
    return created


def _unlocked(connection: Connection, pull: Pull | None, now: datetime) -> Step | UUID:
    """The task to decide on, or why the pull request is left alone before any lock (rule 1, or no responsible task:
    the rule of ADR-1137 section 6 names only a task of `hub.task`, `tasks.responsible`); both are counted once per
    head (`_record`)."""
    if pull is None:
        return Step("left", why="no_task")
    if pull.task_id is None:
        return _record(connection, pull, NO_TASK, now)
    if pull.waits:
        return _record(connection, pull, WAITS, now)
    return pull.task_id


def _held(
    connection: Connection, task: TaskRow, now: datetime, pull: Pull
) -> tuple[Step | None, tuple[Any, ...] | None]:
    """Why the task is left alone (rules 2 to 4; the task's own mode counts only while it is open and not for a pull
    request it handed back, another task the hub drives the pull request for and rules 3 and 4 for a closed one too;
    "Waiting" for an own pull request), else None; and its newest main session (`_NEWEST`, None without one)."""
    named = {"repo": pull.repo, "repo_id": pull.repo_id, "number": pull.number}
    busy = connection.execute(
        _BUSY,
        {"task": task.id, "running": list(RUNNING), "pending": list(PENDING_OPERATIONS), "mode": COORDINATOR, **named},
    ).fetchone()
    if busy is not None and busy[0]:
        return Step("left", why="working"), None
    newest = connection.execute(_NEWEST, (task.id,)).fetchone()
    if newest is None:
        return None, None
    recent = newest[3] is not None and newest[3] > now - GUARD_AFTER
    if newest[1] == STOPPING or (recent and not _told_at_once(connection, pull, newest)):
        ends = None if newest[1] == STOPPING else cast(datetime, newest[3]) + GUARD_AFTER
        return Step("left", why="recent", due=ends), newest
    waits = newest[5] or (newest[4] is not None and newest[4] > now)
    if pull.own and newest[1] in TURN_ENDED and waits:
        ends = newest[4] if newest[4] is not None and newest[4] > now else None
        return Step("left", why="waiting", due=ends), newest
    return None, newest


def _left_by_hub(connection: Connection, pull: Pull) -> bool:
    """Whether the hub stopped leading the pull request for its task and nobody was told since (module docstring, "Left
    by the hub")."""
    named = {"task": pull.task_id, "mode": COORDINATOR, "repo": pull.repo, "repo_id": pull.repo_id}
    key = coordinator.key_of(pull.repo, pull.number)
    row = connection.execute(_LEFT_BY_HUB, {**named, "number": pull.number, "key": key, "kinds": [NOTICE, START]})
    return bool(cast(tuple[bool], row.fetchone())[0])


def _lead_ended(connection: Connection, pull: Pull) -> datetime | None:
    """When the hub stopped leading the pull request (`_LEAD_ENDED`), None when no stored row tells of a lead that
    ended (module docstring, "A silent device")."""
    named = {"mode": COORDINATOR, "repo": pull.repo, "repo_id": pull.repo_id, "number": pull.number}
    row = connection.execute(_LEAD_ENDED, {**named, "key": coordinator.key_of(pull.repo, pull.number)}).fetchone()
    return cast(tuple[datetime | None], row)[0]


def _told_at_once(connection: Connection, pull: Pull, newest: tuple[Any, ...]) -> bool:
    """The head has a refused row its session, whose turn has ended, was not told of (module docstring, "Refused
    rows"), or the hub stopped leading the pull request ("Left by the hub"), and no notice of the head still waits for
    that session, which would name it."""
    if newest[1] not in TURN_ENDED:
        return False
    if not (_untold(connection, pull, newest[0]) or _left_by_hub(connection, pull)):
        return False
    waiting = _newest_order(connection, pull, (NOTICE, START), newest[0])
    return waiting is None or waiting[1]


def _owes(connection: Connection, pull: Pull, task: TaskRow, newest: tuple[Any, ...] | None) -> bool:
    """The guard owes a refused row, or the word that the hub stopped leading, at a head the supervision woke a session
    for (module docstring, "Refused rows", "Left by the hub"): to the session whose turn has ended, or to a new one of
    a task that is closed or has none left to tell."""
    if task.state != CLOSED and newest is not None and newest[1] in TURN_ENDED:
        return _told_at_once(connection, pull, newest)
    return _untold(connection, pull, task=task.id) or _left_by_hub(connection, pull)


def supervised(connection: Connection, pull: Pull) -> bool:
    """Rule 5 (module docstring): the supervision woke a session for the pull request's head or escalated it, for any
    task; read under the pull request's lock (`step`)."""
    head = Jsonb([{"id": str(pull.pull_id), "head": pull.head_sha}])
    row = connection.execute(_SUPERVISED, (pull.repo_id, pull.number, list(HEAD_ROLES), head)).fetchone()
    return bool(cast(tuple[bool], row)[0])


def _rule_5(connection: Connection, pull: Pull, now: datetime) -> Step | None:
    """Rule 5 while the switch `pull_supervision` is on (module docstring): `busy` while the supervision holds the
    pull request's lock (it decides a task of this pull request now), `left` for a head it woke or escalated and the
    guard ordered nothing for, else None; the lock, once taken, is held until the caller's transaction ends."""
    if not pull_lock(connection, pull.pull_id):
        return Step(BUSY, due=now)
    if supervised(connection, pull) and _newest_order(connection, pull, (NOTICE, START)) is None:
        return Step("left", why="supervision")
    return None


def _stopped(connection: Connection, task: TaskRow, newest: tuple[Any, ...] | None) -> bool:
    """A person stopped the open task's newest main session or interrupted its last turn (module docstring,
    "Stopped")."""
    return task.state != CLOSED and newest is not None and any(failover.held(connection, newest[0]))


def _known(pull: Pull, review2_model: str | None) -> wakes.Known | None:
    """What the hub knows of the next step of an own pull request (`Pull.known`), with `review2_model` the one of a
    head whose Review 2 must run again ("Review 2 of another model"); None while the stored one is outdated."""
    found = pull.known
    if found is None or found.outdated is not None:
        return None
    return found if review2_model is None else replace(found, again=True)


_ON_OFFER = (
    "SELECT o.id, o.session_id, o.next_step, o.review2_model FROM hub.core_pull_order o"
    " JOIN hub.session s ON s.id = o.session_id AND s.state = ANY(%s)"
    " JOIN hub.core_repo r ON r.id = o.repo_id"
    " WHERE o.repo_id = %s AND o.number = %s AND o.head_sha = %s AND o.kind IN ('notice', 'start')"
    " AND o.delivered_at IS NULL AND o.retired_at IS NULL AND o.next_step IS NOT NULL AND o.task_id = %s AND "
)
_OFFERED = _ON_OFFER + "NOT " + _word(order="o", repo="r.full_name") + " ORDER BY o.ordered_at, o.id"
"""The orders of the head that resting sessions of the task were not handed yet, by the index `core_pull_order_head`;
not the word that the hub stopped leading (`_word`), which is owed whoever has the step and is therefore retired, while
its task is the responsible one, only for the model it names (`_OFFERED_WORDS`)."""
_OFFERED_WORDS = _ON_OFFER + "o.review2_model IS NOT NULL AND " + _word(order="o", repo="r.full_name", started=True)
"""The word that the hub stopped leading among these orders, where it names a model for Review 2 (`_retire_words`);
also the one that came with a start, so that its session need not rest for `GUARD_AFTER` before the right one comes."""
_WORD_WAITS = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_order o JOIN hub.core_repo r ON r.id = o.repo_id"
    " WHERE o.repo_id = %s AND o.number = %s AND o.head_sha = %s AND o.kind IN ('notice', 'start')"
    " AND o.delivered_at IS NULL AND o.retired_at IS NULL AND o.session_id = %s AND "
    + _word(order="o", repo="r.full_name")
    + ")"
)
"""The word that the hub stopped leading (`_word`) still waits for the session at the head, by the index
`core_pull_order_head`."""
_WORDS = (
    "SELECT o.id FROM hub.core_pull_order o JOIN hub.core_repo r ON r.id = o.repo_id WHERE o.id = ANY(%s) AND "
    + _word(order="o", repo="r.full_name")
)
"""The ones of the orders that carry the word that the hub stopped leading (`_word`), by the primary key."""
_FORMER = (
    "SELECT o.id, o.session_id, o.next_step, o.task_id FROM hub.core_pull_order o"
    " JOIN hub.session s ON s.id = o.session_id AND s.state <> ALL(%s)"
    " WHERE o.repo_id = %s AND o.number = %s AND o.head_sha = %s AND o.kind IN ('notice', 'start')"
    " AND o.delivered_at IS NULL AND o.retired_at IS NULL AND o.task_id IS DISTINCT FROM %s::uuid"
    " ORDER BY o.ordered_at, o.id LIMIT %s"
)
"""The oldest orders of the head that sessions of other tasks than the responsible one were not handed yet and still
could be, by the index `core_pull_order_head`."""
FORMER_LIMIT = 50
"""The orders of former tasks one transaction retires at most (`_retire_former`), since it holds the global audit lock
meanwhile, for which every other writer of the hub waits."""
_RETIRE = (
    "UPDATE hub.core_pull_order SET retired_at = %s, retired_session = session_id, session_id = NULL"
    " WHERE id IN (SELECT id FROM hub.core_pull_order WHERE id = ANY(%s)"
    " AND delivered_at IS NULL AND retired_at IS NULL FOR UPDATE SKIP LOCKED) RETURNING id"
)
"""Retire the orders nobody else holds: a device's report holds its order while it waits for the audit lock, which the
guard has here, so an order that is being reported is left to that report. The session moves to `retired_session`, so no
listing finds an order retired here, whatever release the listing is of (module docstring, "Retired")."""


def _retire(
    connection: Connection,
    pull: Pull,
    task: TaskRow,
    now: datetime,
    *,
    holds: Callable[[str, str | None], bool] | None = None,
) -> None:
    """Retire the orders of an own pull request on offer to a resting session of the task (module docstring, "Retired"):
    every one, or those for which `holds`, asked with its step and the model it names for Review 2, says no."""
    if not pull.own:
        return
    place = (list(TURN_ENDED), pull.repo_id, pull.number, pull.head_sha, task.id)
    offered = connection.execute(_OFFERED, place).fetchall()
    ended = {row[0]: (task, row[1], row[2]) for row in offered if holds is None or not holds(row[2], row[3])}
    _take_back(connection, pull, now, ended)


def _retire_words(connection: Connection, pull: Pull, task: TaskRow, now: datetime) -> None:
    """Retire the word that the hub stopped leading where it names another model for Review 2 than the head needs now
    (module docstring, "Left by the hub"): no device takes it any more (`on_offer`), and while it waited it would hold
    back every other order of the head. Nobody was told then, so the word is owed again (`_left_by_hub`)."""
    if not pull.own:
        return
    place = (list(TURN_ENDED), pull.repo_id, pull.number, pull.head_sha, task.id)
    words = connection.execute(_OFFERED_WORDS, place).fetchall()
    if words:
        model = review2_due(connection, pull)
        _take_back(connection, pull, now, {row[0]: (task, row[1], row[2]) for row in words if row[3] != model})


def _retire_former(connection: Connection, pull: Pull, now: datetime) -> bool:
    """Retire the orders made for a task that is responsible for the pull request no longer (module docstring,
    "Retired"), whoever its author is and whatever the responsible task does now: what that one is ordered next asks
    nothing of them, so both would get the same work. The other tasks are only read: their rows take no lock. At most
    `FORMER_LIMIT` at once, the oldest first; whether that were all."""
    place = (list(ENDED), pull.repo_id, pull.number, pull.head_sha, pull.task_id, FORMER_LIMIT + 1)
    found = connection.execute(_FORMER, place).fetchall()
    if not found:
        return True
    former = found[:FORMER_LIMIT]
    wait_audit_lock(connection)
    # the hub never deletes a task (E-66), and an order with a session has one
    made_for = read_tasks(connection, {row[3] for row in former})
    _take_back(connection, pull, now, {row[0]: (made_for[row[3]], row[1], row[2]) for row in former})
    return len(found) <= FORMER_LIMIT


def _take_back(
    connection: Connection, pull: Pull, now: datetime, ended: dict[UUID, tuple[TaskRow, UUID, str | None]]
) -> None:
    """Retire the orders (`_RETIRE`), each given with the task and the session it was made for and its step, and audit
    each one on that task, all of them with one append and in the order given."""
    if not ended:
        return
    retired = {order for (order,) in connection.execute(_RETIRE, (now, list(ended))).fetchall()}
    written = []
    for order, (task, session, word) in ended.items():
        if order not in retired:
            continue
        detail: dict[str, Any] = {"pull_id": str(pull.pull_id), "number": pull.number, "step": RETIRED}
        if word is not None and word != wakes.UNKNOWN:
            detail["next_step"] = word
        written.append(audit_row(HUB, AUDIT, task, now, detail=detail, session_id=session))
    if written:
        append_audits(connection, written)


@dataclass(frozen=True)
class Offered:
    """An order of an own pull request its device could take now (`agent_hub.notices.pull.listed`)."""

    order: UUID
    session: UUID
    pull: Pull
    word: str
    """The step the order names, or `wakes.UNKNOWN`."""
    model: str | None
    """The model it names for a new Review 2."""
    ordered_at: datetime


_LEFT = (
    "SELECT k.session, h.stopped OR h.interrupted"
    " OR EXISTS (SELECT 1 FROM hub.session r WHERE r.task_id = k.task AND r.state = ANY(%(running)s))"
    " OR EXISTS (SELECT 1 FROM hub.operation c WHERE c.task_id = k.task AND c.state = ANY(%(pending)s))"
    " FROM unnest(%(sessions)s::uuid[], %(tasks)s::uuid[]) AS k(session, task)"
    " CROSS JOIN LATERAL (" + failover.HELD_SQL.replace("%s", "k.session") + ") AS h(stopped, interrupted)"
)
"""For each resting main session whether the guard leaves its task alone now: a person stopped it ("Stopped"), or an
agent of the task works (rule 3)."""


_CONFLICT_TOLD = (
    "SELECT k.key, max(x.until) FROM unnest(%(keys)s::uuid[], %(pulls)s::uuid[], %(tasks)s::uuid[],"
    " %(after)s::timestamptz[]) AS k(key, pull, task, after) JOIN hub.core_pull p ON p.id = k.pull CROSS JOIN LATERAL"
    " (SELECT coalesce(f.taken_at, 'infinity'::timestamptz) AS at,"
    " coalesce(f.taken_at, f.ordered_at) + %(again)s AS until FROM hub.pr_fix f"
    " WHERE f.pull_id = p.id AND f.head_sha = p.head_sha AND f.task_id = k.task"
    " AND f.state IN ('ordered', 'handed', 'taken') AND f.cleared_at IS NULL"
    " UNION ALL SELECT t.told_at, coalesce(t.told_at + %(again)s, w.conflict_at + %(first)s)"
    " FROM hub.pr_link_watch w LEFT JOIN LATERAL (SELECT w.told_at FROM hub.session s WHERE s.id = w.told_session_id"
    f" AND s.task_id = k.task AND w.told_key = w.conflict_key AND {watch.TOLD_HEAD}) t ON true"
    " WHERE w.repo_id = p.repo_id AND w.number = p.number AND w.repo_id IS NOT NULL AND w.state = 'conflict') x"
    " WHERE x.until > %(now)s AND (k.after IS NULL OR x.at > k.after) GROUP BY k.key"
)
"""Until when the conflict of each pull request is told by its own prompt (module docstring, "A conflict that was
told"): `again` after auto-fix's order of the head was taken, or ordered while nobody took it, and after the watch told
a session of the task (of this head, `watch.TOLD_HEAD`), or `first` after the watch first saw a conflict nobody of the task was told of; of a prompt given
after `after`, where one is named; an open order is still to come, whatever its time. A conflict nobody was told of is
no prompt, so it never holds back a notice that was ordered already: that notice is the conflict's first one, and the
watch counts it as told (`contexts.watch`, "Once per conflict"). By the indexes `pr_fix_pull` and
`pr_link_watch_pull` and the primary keys."""


def _conflict_told(
    connection: Connection, asked: Sequence[tuple[UUID, UUID, UUID | None, datetime | None]], now: datetime
) -> dict[UUID, datetime]:
    """`_CONFLICT_TOLD` for each `(key, pull, task, after)` by its key, the ones that are not told left out."""
    if not asked:
        return {}
    named = {
        "keys": [one[0] for one in asked],
        "pulls": [one[1] for one in asked],
        "tasks": [one[2] for one in asked],
        "after": [one[3] for one in asked],
        "again": REPEAT_AFTER,
        "first": GUARD_AFTER,
        "now": now,
    }
    return dict(connection.execute(_CONFLICT_TOLD, named).fetchall())


def on_offer(connection: Connection, offered: Sequence[Offered], now: datetime) -> set[UUID]:
    """The ones of the orders that still hold as the next pass of the guard would judge them (module docstring,
    "Retired"), read in three statements, one more for an order that names a model and one for all that name a conflict
    (`_conflict_told`); nothing is written, since a request asks. An order is never judged as of a time before it was
    made. The word that the hub stopped leading (`_word`) holds whoever has the step, as long as the guard does not
    leave its task alone."""
    if not offered:
        return set()
    asked = {
        "running": list(RUNNING),
        "pending": list(PENDING_OPERATIONS),
        "sessions": [one.session for one in offered],
        "tasks": [one.pull.task_id for one in offered],
    }
    left = {session for session, alone in connection.execute(_LEFT, asked).fetchall() if alone}
    times = {one.order: max(now, one.ordered_at) for one in offered}
    known = wakes.look(connection, {one.pull.pull_id: times[one.order] for one in offered})
    words = {order for (order,) in connection.execute(_WORDS, ([one.order for one in offered],)).fetchall()}
    told = _conflict_told(
        connection,
        [
            (one.order, one.pull.pull_id, one.pull.task_id, one.ordered_at)
            for one in offered
            if one.word == wakes.CONFLICT and one.order not in words
        ],
        now,
    )
    found: set[UUID] = set()
    for one in offered:
        if one.order in told or one.session in left:
            continue
        if one.model is not None and review2_due(connection, one.pull) != one.model:
            continue
        if one.order in words:
            found.add(one.order)
            continue
        present = known.get(one.pull.pull_id)
        if present is not None and one.model is not None:
            present = replace(present, again=True)
        if wakes.offer(present, one.word, times[one.order]) == wakes.STANDS:
            found.add(one.order)
    return found


def _holds(pull: Pull, now: datetime, found: wakes.Known | None) -> Step | None:
    """Why no order is given now, whatever it is for (module docstring, "The next step"): a person has the next step, or
    something runs (`wakes.runs`). None otherwise, and always for a pull request of another author."""
    if not pull.own:
        return None
    if wakes.holder(found) == wakes.PERSON:
        return Step("left", why="person_next")
    until = wakes.runs(found, now)
    return Step("left", why="runs", due=until) if until is not None else None


def _rests(
    connection: Connection,
    pull: Pull,
    task: TaskRow,
    now: datetime,
    *,
    found: wakes.Known | None,
    effects: Effects,
    beyond: bool = False,
) -> Step | None:
    """Why a wake that is due is not given (module docstring, "The next step", "The limit"), None when it is: `_holds`,
    or the wakes are used up, which is recorded and shown the first time. An order `beyond` the limit, of a refused row
    the session was not told of, waits for `_holds` alone. Never for a pull request of another author."""
    holds = _holds(pull, now, found)
    if holds is not None or beyond or not pull.own:
        return holds
    word = wakes.step(found)
    used_up, limited = wakes.given(connection, pull.repo_id, pull.number, task.id, word or wakes.UNKNOWN)
    if not used_up:
        return None
    return _limit(connection, pull, task, now, word=word, limited=limited, effects=effects)


def _limit(
    connection: Connection,
    pull: Pull,
    task: TaskRow,
    now: datetime,
    *,
    word: str | None,
    limited: bool,
    effects: Effects,
) -> Step:
    """Record the `limit` with the open step `word` and show it, once per state (`limited`: it is recorded). A closed
    task shows nothing, so it is opened again without a session (`_reopen`); a person who closes it once more is not
    overruled, since the state has its `limit`."""
    if limited:
        return Step("left", why=wakes.LIMIT)
    if task.state == CLOSED:
        task = _reopen(connection, task, now, effects)
    _order(connection, pull, task, kind=wakes.LIMIT, session=None, now=now, next_step=word)
    _show(connection, task, now, effects)
    return Step(wakes.LIMIT)


def _reopen(connection: Connection, task: TaskRow, now: datetime, effects: Effects) -> TaskRow:
    """The closed task open again and idle, without a new session, as a person's change of its status opens it
    (`agent_hub.tasks.fields`); the row's trigger takes it out of the completed ones."""
    opened = write_state(connection, task, IDLE, None, now, actor=HUB, effects=effects)
    effects.org_frame(task.org_id, "task", rows.task_json(connection, task.id) or {})
    return opened


def _show(connection: Connection, task: TaskRow, now: datetime, effects: Effects) -> None:
    """The attention record of the task with what the guard just recorded."""
    from agent_hub.attention import store as attention  # noqa: PLC0415 - the attention area reads `wakes` of this one

    attention.refresh(connection, task.id, now, effects)


def _silence(
    connection: Connection, pull: Pull, newest: tuple[Any, ...], now: datetime, *, ordered_at: datetime
) -> datetime:
    """Since when the session's device takes no notice of the pull request: the latest of the first order it did not
    take, of the end of the session's own wait and of the end of its last turn, which is read only once the others are
    `REPEAT_AFTER` ago. The caller orders nothing while it is less than `REPEAT_AFTER` ago, and looks again then."""
    since = wakes.untaken_since(connection, pull.repo_id, pull.number, newest[0]) or ordered_at
    if newest[4] is not None:
        since = max(since, cast(datetime, newest[4]))
    if since <= now - REPEAT_AFTER:  # only then the end of the last turn is read
        since = max(since, wakes.turn_ended(connection, newest[0]) or since)
    return since


def _offered(
    connection: Connection, pull: Pull, newest: tuple[Any, ...], now: datetime, *, order: tuple[datetime, bool]
) -> Step | tuple[datetime, datetime]:
    """`told`, with the time to look again, while the newest order of the session is no silence yet: the pull request
    is of another author, the notice was handed or was on offer for less than `GUARD_AFTER`, or the silence
    (`_silence`), or the last time the pull request was opened again, is less than `REPEAT_AFTER` old; else since when
    the device is silent, and since when the notice was on offer to it."""
    ordered_at, delivered = order
    if not pull.own or delivered:
        return Step("told", due=ordered_at + REPEAT_AFTER if delivered else None)
    if ordered_at > now - GUARD_AFTER:
        return Step("told", due=ordered_at + GUARD_AFTER)
    since = _silence(connection, pull, newest, now, ordered_at=ordered_at)
    offered = since
    if since <= now - REPEAT_AFTER:
        # closed meanwhile, the pull request had its notice on offer only since it was opened again
        offered = max(since, wakes.reopened(connection, pull.repo_id, pull.number) or since)
    return Step("told", due=offered + REPEAT_AFTER) if offered > now - REPEAT_AFTER else (since, offered)


def _kept_back(pull: Pull, now: datetime, found: wakes.Known | None) -> Step | None:
    """Why a notice no device took says nothing of its device yet: it is kept back now (`_holds`, `wakes.offer`), so
    nobody can take it, or what was kept back was not on offer for `GUARD_AFTER` in all (`wakes.Known.free`)."""
    holds = _holds(pull, now, found)
    if holds is not None:
        return holds
    free = None if found is None else found.free
    return Step("told", due=free + GUARD_AFTER) if free is not None and free > now - GUARD_AFTER else None


def _unheard(
    connection: Connection,
    pull: Pull,
    task: TaskRow,
    newest: tuple[Any, ...],
    now: datetime,
    *,
    order: tuple[datetime, bool],
    effects: Effects,
    review2_model: str | None,
) -> Step:
    """The step while the newest order of the session holds the next one back: `told`, or for an own pull request whose
    notice the device did not take within `REPEAT_AFTER` (`_silence`, and the last time the pull request was opened
    again, `_offered`) the order `unheard`, once per silence and head (module docstring, "A silent device"), and never
    before the present notice was on offer for `GUARD_AFTER`, without the waits that kept it back (`_kept_back`). A
    session already silent keeps the beginning of that silence, but none begins before the hub stopped leading the pull
    request (`_lead_ended`), which is read only where an `unheard` is due."""
    silent = _offered(connection, pull, newest, now, order=order)
    if isinstance(silent, Step):
        return silent
    since, offered = silent
    recorded = _newest_order(connection, pull, (wakes.UNHEARD,), newest[0])
    if recorded is not None and recorded[0] > since:
        return Step("left", why=wakes.UNHEARD)
    found = _known(pull, review2_model)
    kept_back = _kept_back(pull, now, found)
    if kept_back is not None:
        return kept_back
    led = _lead_ended(connection, pull)
    if led is not None and led > now - REPEAT_AFTER:
        return Step("told", due=led + REPEAT_AFTER)
    began = wakes.silent_since(connection, task.id, newest[0]) or offered
    began = max(began, led or began)
    _order(
        connection,
        pull,
        task,
        kind=wakes.UNHEARD,
        session=newest[0],
        now=now,
        next_step=wakes.step(found),
        silent_since=began,
    )
    _show(connection, task, now, effects)
    return Step(wakes.UNHEARD)


def _word_waits(connection: Connection, pull: Pull, session: UUID) -> bool:
    """Whether the word that the hub stopped leading still waits for the session at the head (`_WORD_WAITS`)."""
    place = (pull.repo_id, pull.number, pull.head_sha, session)
    return bool(cast(tuple[bool], connection.execute(_WORD_WAITS, place).fetchone())[0])


def _told_again(pull: Pull, waits: Step, device: UUID, now: datetime, review2_model: str | None) -> Step:
    """The step `waits` of a pull request whose newest notice no device took yet, after the orders that hold no longer
    were retired (module docstring, "Told again"): with the `device` to hint while that notice is on offer, else due at
    the latest when what keeps it back counts as lost (`wakes.runs`)."""
    if not pull.own:  # its notice is never kept back
        return waits
    until = wakes.runs(_known(pull, review2_model), now)
    if until is None:
        return replace(waits, device=device)
    return replace(waits, due=until if waits.due is None else min(waits.due, until))


def _notice(
    connection: Connection,
    pull: Pull,
    task: TaskRow,
    newest: tuple[Any, ...],
    now: datetime,
    *,
    effects: Effects,
    review2_model: str | None = None,
    others: Others | None = None,
) -> Step:
    """The notice to a newest main session whose turn has ended; the session the hub started for this head carries
    its notice already (its `start` order). Again (module docstring, "Again") once the newest notice or start of this
    head to this session was handed and is at least `REPEAT_AFTER` old, or at once for a refused row it was not told of
    or a pull request the hub stopped leading (`_told_at_once`), unless the pull request rests (`_rests`) or its
    conflict was told (`_conflict_rests`); the notice of a conflict brings those of the task's others
    (`_with_others`, `others` as `_others_due` read them)."""
    at_once = _told_at_once(connection, pull, newest)
    order = None if at_once else _newest_order(connection, pull, (NOTICE, START), newest[0])
    if order is not None and not _due(order, now, delivered=True):
        waits = _unheard(connection, pull, task, newest, now, order=order, effects=effects, review2_model=review2_model)
        if order[1]:
            return waits
        if pull.own and _word_waits(connection, pull, newest[0]):  # whoever has the step, it is never kept back
            return replace(waits, device=newest[2])
        return _told_again(pull, waits, newest[2], now, review2_model)
    found = _known(pull, review2_model)
    # the word that the hub stopped leading waits for no step either ("Left by the hub")
    left = at_once and _left_by_hub(connection, pull)
    rests = None if at_once else _conflict_rests(connection, pull, task, newest[0], now, found=found)
    if rests is None and not left:
        rests = _rests(connection, pull, task, now, found=found, effects=effects, beyond=at_once)
    if rests is not None:
        return rests
    word = wakes.step(found)
    _order(
        connection,
        pull,
        task,
        kind=NOTICE,
        session=newest[0],
        now=now,
        review2_model=review2_model,
        next_step=word,
    )
    if others is not None and others.session == newest[0] and review2_model is None and not at_once:
        _with_others(connection, others, task, newest, now, effects=effects)
    return Step(NOTICE, device=newest[2], due=now + REPEAT_AFTER)


_CONFLICTS_HANDED = (
    "SELECT max(o.delivered_at) FROM (SELECT DISTINCT ct.repo_id, ct.number FROM hub.core_pull_task ct"
    " WHERE ct.task_id = %(task)s) k JOIN hub.core_pull_order o ON o.repo_id = k.repo_id AND o.number = k.number"
    " WHERE o.session_id = %(session)s AND o.kind = 'notice' AND o.next_step = 'conflict'"
    " AND o.delivered_at > %(since)s AND (o.repo_id, o.number) <> (%(repo)s, %(number)s)"
)
"""When the session was last handed a notice of a conflict of another pull request of its task since `since`, by the
index of `hub.core_pull_task` on the task and the index `core_pull_order_head`."""


def _conflict_rests(
    connection: Connection, pull: Pull, task: TaskRow, session: UUID, now: datetime, *, found: wakes.Known | None
) -> Step | None:
    """Why no notice of an own pull request's conflict is given now: the conflict has its own prompt (`_conflict_told`),
    the session was handed a notice of other conflicts of its task less than `REPEAT_AFTER` ago, or the conflict watch
    reminded the task of them or is about to (`watch.guard_waits`; module docstring, "One notice for the conflicts of a
    task"). None for every other step."""
    if not pull.own or wakes.step(found) != wakes.CONFLICT:
        return None
    until = _conflict_told(connection, [(pull.pull_id, pull.pull_id, task.id, None)], now).get(pull.pull_id)
    if until is None:
        named = {"task": task.id, "session": session, "repo": pull.repo_id, "number": pull.number}
        row = connection.execute(_CONFLICTS_HANDED, {**named, "since": now - REPEAT_AFTER}).fetchone()
        handed = cast(tuple[datetime | None], row)[0]
        until = None if handed is None else handed + REPEAT_AFTER
    if until is None:
        until = watch.guard_waits(connection, task.id, pull.repo_id, pull.number, now)
    return None if until is None else Step("left", why="conflict", due=until)


OTHERS_MAX = 25
"""The other pull requests one notice of a conflict brings with it at most (`_others_due`, `_with_others`): each is
ordered and audited under the global audit lock, a few statements by keys."""
_OTHERS = (
    "SELECT DISTINCT p.repo_id, p.number FROM hub.core_pull_task ct JOIN hub.core_pull p ON p.repo_id = ct.repo_id"
    " AND p.number = ct.number AND p.state = 'open' JOIN hub.core_repo r ON r.id = p.repo_id AND r.unlisted_at IS NULL"
    " AND r.coordinated AND r.full_name IS NOT NULL JOIN hub.core_pull_shown s ON s.pull_id = p.id"
    " AND 'conflict' = ANY(s.blockers) WHERE ct.task_id = %(task)s"
    " AND (p.repo_id, p.number) <> (%(repo)s, %(number)s) ORDER BY p.repo_id, p.number LIMIT %(most)s"
)
"""The other open pull requests of the task whose stored next step names a conflict, by the index of
`hub.core_pull_task` on the task and the primary keys."""


@dataclass(frozen=True)
class Others:
    """The task's other conflicts whose notice may go with the one of the pass, as read before the audit lock
    (`_others_due`): for the session that was the task's newest then."""

    session: UUID
    pulls: tuple[Pull, ...]


def _others_due(connection: Connection, pull: Pull, task: UUID, now: datetime) -> Others | None:
    """The other conflicts of the task whose notice is due beside the one of `pull` (module docstring, "One notice for
    the conflicts of a task"), None when `pull` itself gets no notice of a conflict now. Each is judged as its own pass
    would judge it (`_conflict_due`) and its turn is held until the caller's transaction ends; one another transaction
    decides, and one with a word of its own - a refused row, a Review 2 of another model, the word that the hub stopped
    leading -, is left to its own pass. Read before the audit lock, which these reads would hold for every writer."""
    if not pull.own or wakes.step(_known(pull, None)) != wakes.CONFLICT:
        return None
    newest = connection.execute(_NEWEST, (task,)).fetchone()
    if newest is None or newest[1] not in TURN_ENDED:
        return None
    if not _due(_newest_order(connection, pull, (NOTICE, START), newest[0]), now, delivered=True):
        return None
    if _conflict_told(connection, [(pull.pull_id, pull.pull_id, task, None)], now):
        return None
    named = {"task": task, "repo": pull.repo_id, "number": pull.number, "most": OTHERS_MAX}
    found: list[Pull] = []
    for repo_id, number in connection.execute(_OTHERS, named).fetchall():
        if not _turn(connection, repo_id, number):
            continue
        other = read_pull(connection, repo_id, number)
        if other is None or not other.own or other.waits or other.task_id != task:
            continue
        known = wakes.look(connection, {other.pull_id: now}).get(other.pull_id)
        other = replace(other, records=pull.records, decides=pull.decides, known=known, supervision=pull.supervision)
        if _conflict_due(connection, other, newest, now):
            found.append(other)
    return Others(newest[0], tuple(found))


def _conflict_due(connection: Connection, pull: Pull, newest: tuple[Any, ...], now: datetime) -> bool:
    """Whether the conflict of `pull`, another own pull request of the task, is the next step and none of the rules its
    own pass asks leaves it alone, without those `_with_others` asks under the audit lock."""
    if wakes.step(_known(pull, None)) != wakes.CONFLICT:
        return False
    if pull.supervision and _rule_5(connection, pull, now) is not None:
        return False
    if _told_at_once(connection, pull, newest) or review2_due(connection, pull) is not None:
        return False
    if not _due(_newest_order(connection, pull, (NOTICE, START), newest[0]), now, delivered=True):
        return False
    return not basetake.leads(  # rule 6
        connection, org=pull.org_id, repo=pull.repo, number=pull.number, pull=pull.pull_id, now=now
    )


def _with_others(
    connection: Connection, others: Others, task: TaskRow, newest: tuple[Any, ...], now: datetime, *, effects: Effects
) -> None:
    """Order the notices of `others` beside the one of the pass. Under the audit lock it asks again only what another
    holder of that lock may have changed since they were read: whether the conflict was told (one statement for all),
    whether the task or the hub's lead leaves it alone (`_held`) and whether its wakes are used up (`_rests`). Their
    audit rows are one append (ADR-1191)."""
    asked = [(other.pull_id, other.pull_id, task.id, None) for other in others.pulls]
    told = _conflict_told(connection, asked, now)
    audited: list[AuditRow] = []
    for other in others.pulls:
        if other.pull_id in told or _held(connection, task, now, other)[0] is not None:
            continue
        if _rests(connection, other, task, now, found=_known(other, None), effects=effects) is None:
            _order(
                connection,
                other,
                task,
                kind=NOTICE,
                session=newest[0],
                now=now,
                next_step=wakes.CONFLICT,
                audited=audited,
            )
    if audited:
        append_audits(connection, audited)


def _review2_first(
    connection: Connection,
    pull: Pull,
    task: TaskRow,
    newest: tuple[Any, ...] | None,
    now: datetime,
    *,
    model: str,
    online_seconds: int,
    effects: Effects,
) -> Step | None:
    """The first order of a head whose Review 2 names another model (module docstring, "Review 2 of another model"):
    at once a notice to the session whose turn has ended, or a new main session of a closed task or of one whose
    session ended; None while a notice of the head still waits undelivered for that session (the told one follows
    once it was handed) or its conflict was told (`_conflict_rests`), or while a person has the next step of an own
    pull request or something runs for it (`_holds`: a step before Review 2, or the merge that waits in the queue and is
    refused there). Of an own one the order keeps the open step, so it counts as a wake of that state like any other
    ("The limit")."""
    found = _known(pull, model)
    word = wakes.step(found)
    if _holds(pull, now, found) is not None:
        return None
    if task.state != CLOSED and newest is not None and newest[1] in TURN_ENDED:
        waiting = _newest_order(connection, pull, (NOTICE, START), newest[0])
        if waiting is not None and not waiting[1]:
            return None
        if _conflict_rests(connection, pull, task, newest[0], now, found=found) is not None:
            return None
        kind, session, device = NOTICE, newest[0], newest[2]
    else:
        kind, session, device = START, start_main(connection, task, now, online_seconds, effects), None
    _order(connection, pull, task, kind=kind, session=session, now=now, review2_model=model, next_step=word)
    return Step(kind, device=device, due=now + REPEAT_AFTER)


_TURN = "SELECT pg_try_advisory_xact_lock(hashtextextended('openpulls:' || %s::uuid || ':' || %s::int, 0))"


def _turn(connection: Connection, repo_id: UUID, number: int) -> bool:
    """The turn of the pull request, tried and never waited for (module docstring, "Locks"); held until the caller's
    transaction ends."""
    row = connection.execute(_TURN, (repo_id, number)).fetchone()
    return bool(cast(tuple[bool], row)[0])


def _begin(
    connection: Connection, repo_id: UUID, number: int, now: datetime, *, records: str, decides: bool
) -> tuple[Pull | None, Step | UUID]:
    """The pull request as it is once its turn is held, and the task to decide on or why it is left alone (`_unlocked`);
    `busy`, with nothing read, while another transaction has the turn. The orders of a formerly responsible task end
    here, before any rule that leaves the pull request alone (`_retire_former`). While more of them are left than one
    transaction retires, it answers `busy` as well: what it retired is committed, nothing is ordered beside the rest,
    and the decision is repeated a moment later."""
    if not _turn(connection, repo_id, number):
        return None, Step(BUSY, due=now)
    pull = read_pull(connection, repo_id, number)
    if pull is not None:
        # before every rule, so that a wait is dated while the task works or its turn just ended (`wakes.seen`)
        known = wakes.seen(connection, pull.pull_id, now) if pull.own else None
        pull = replace(pull, records=records, decides=decides, known=known)
        if not _retire_former(connection, pull, now):
            return pull, Step(BUSY, why="former", due=now)
    return pull, _unlocked(connection, pull, now)


def step(
    connection: Connection,
    repo_id: UUID,
    number: int,
    now: datetime,
    *,
    online_seconds: int,
    effects: Effects,
    supervision: bool = False,
    records: str = kinds.OFF,
    decides: bool = False,
) -> Step:
    """The rule for one pull request in the caller's transaction (module docstring); `supervision` is whether the
    switch `pull_supervision` is on (rule 5), `records` the level of the records (`kinds.level`, "Records"),
    `decides` whether the switch `records_decide` is on (`Pull.decides`)."""
    pull, found = _begin(connection, repo_id, number, now, records=records, decides=decides)
    if isinstance(found, Step):
        return found
    # `_unlocked` returned a task, so the pull request was read and is not None - the casts only narrow the types
    pull = replace(cast(Pull, pull), supervision=supervision)
    others = _others_due(connection, pull, found, now)
    # waited for and not only tried, as `watch._task_free` would: a queue of other writers would leave every step `busy`
    wait_audit_lock(connection)
    if not prompt_lock(connection, found) or not watch._task_free(connection, found, write=True):
        return Step(BUSY, due=now)
    # `tasks.responsible` names only a task of `hub.task`, and the hub never deletes a task (E-66)
    task = cast(TaskRow, lock_task(connection, found))
    guarded = _rule_5(connection, pull, now) if supervision else None
    _retire_words(connection, pull, task, now)  # before every rule that asks whether the word is still owed
    if guarded is not None and (guarded.kind == BUSY or not (pull.refused or _left_by_hub(connection, pull))):
        return guarded
    held, newest = _held(connection, task, now, pull)
    if held is not None:
        if held.why == "working":  # a subagent or an operation, where the main session rests
            _retire(connection, pull, task, now)
        return held
    # the supervision's wake of the head named no refused row ("Refused rows"), nor that the hub stopped leading
    if guarded is not None and not _owes(connection, pull, task, newest):
        return guarded
    # rule 6: the hub takes the base in, or waits for its turn to; what the task must be told all the same comes first
    based = not pull.refused and basetake.leads(
        connection, org=pull.org_id, repo=pull.repo, number=pull.number, pull=pull.pull_id, now=now
    )
    if based:
        _retire(connection, pull, task, now)
    return (
        Step("left", why="base", due=basetake.place_ends(connection, pull.pull_id, now))
        if based and not _left_by_hub(connection, pull)
        else _ordered_step(
            connection, pull, task, newest, now, online_seconds=online_seconds, effects=effects, others=others
        )
    )


def _ordered_step(
    connection: Connection,
    pull: Pull,
    task: TaskRow,
    newest: tuple[Any, ...] | None,
    now: datetime,
    *,
    online_seconds: int,
    effects: Effects,
    others: Others | None,
) -> Step:
    """The order of a pull request no other rule leaves alone (module docstring), none for an own one whose task a
    person stopped (`_stopped`) or whose stored next step is outdated for a moment (`wakes.unread`, not for the word to
    a resting session that the hub stopped leading): what is on offer and no longer holds is retired (`_retire`); then
    comes the once of a head whose Review 2 names another model
    ("Review 2 of another model"), else a notice to the session whose turn has ended or a takeover, each naming that
    model while the head stays so."""
    if pull.own and _stopped(connection, task, newest):
        _retire(connection, pull, task, now)
        return Step("left", why="stopped")
    resting = newest if task.state != CLOSED and newest is not None and newest[1] in TURN_ENDED else None
    until = wakes.unread(pull.known, now)
    if until is not None and (resting is None or not _left_by_hub(connection, pull)):
        return Step("left", why="outdated", due=until)
    model = review2_due(connection, pull)
    found = _known(pull, model)
    _retire(
        connection,
        pull,
        task,
        now,
        holds=lambda word, named: named in (None, model) and wakes.offer(found, word, now) != wakes.OBSOLETE,
    )
    if model is not None and not _told_review2(connection, pull, task.id):
        first = _review2_first(
            connection, pull, task, newest, now, model=model, online_seconds=online_seconds, effects=effects
        )
        if first is not None:
            return first
    if resting is not None:
        return _notice(connection, pull, task, resting, now, effects=effects, review2_model=model, others=others)
    return _takeover(connection, pull, task, now, online_seconds=online_seconds, effects=effects, review2_model=model)


def _takeover(
    connection: Connection,
    pull: Pull,
    task: TaskRow,
    now: datetime,
    *,
    online_seconds: int,
    effects: Effects,
    review2_model: str | None = None,
) -> Step:
    """A new main session of a closed task or of one whose session ended (module docstring): the first start of this
    head at once; when a session the hub started for this head ended again without a new head, the record `gave_up`
    once, and a new start whenever the newest start of this head is at least `REPEAT_AFTER` old ("Again") or the head
    has a refused row none of its orders had ("Refused rows") or the hub stopped leading it ("Left by the hub"). A start
    is not given while the pull request rests (`_rests`), but for a refused row: the new session never believed that the
    hub leads, so the end of that lead makes its start due and no more. Only the starts and the rows of this task count:
    a session of a formerly responsible one was not this one's."""
    newest = _newest_order(connection, pull, (START,), task=task.id)
    if newest is not None and not _ordered(connection, pull, GAVE_UP):
        _order(connection, pull, task, kind=GAVE_UP, session=None, now=now)
        return Step(GAVE_UP, due=now)
    untold = _untold(connection, pull, task=task.id)
    if newest is not None and not untold and not _due(newest, now) and not _left_by_hub(connection, pull):
        return Step("told", due=newest[0] + REPEAT_AFTER)
    found = _known(pull, review2_model)
    rests = _rests(connection, pull, task, now, found=found, effects=effects, beyond=untold)
    if rests is not None:
        return rests
    session = start_main(connection, task, now, online_seconds, effects)
    word = wakes.step(found)
    _order(connection, pull, task, kind=START, session=session, now=now, review2_model=review2_model, next_step=word)
    return Step(START, due=now + REPEAT_AFTER)
