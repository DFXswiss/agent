"""The attention record of a task as a pure function of its metadata (ADR-076 section 2, normative).

`derive(inputs)` applies the rules in order; the first that applies decides (rule 2a: KOR-50, ADR-081 section 5), except
that an open question (rule 3a) comes before the record of every other rule but closed and the `needs_decision` reasons
`BEFORE_ANSWER` (`credit_empty`, `device_missing`, `quota_choice`) of any rule (ADR-076 addendum 2026-12-14) and the
record of rule 2b (ADR-4759):

1. task `closed` → `done/closed`;
1a. the task is an open step, a task a session captured with `person.request` before #3282 (`Inputs.step_of`,
   ADR-2911) →
   `needs_decision/assigned` (ref: the user it waits for) until it is closed, whatever else happens to it: also one
   for the owner of the asking task, one the person began and one an agent works on or failed at. So it never
   leaves its person's list before it is done, and its `since` stays the time it was recorded. When the other rules
   give a record of `BEFORE_ANSWER`, the agent on the step waits for credit, a device or model quota: the record names
   that reason beside its own (`Attention.need`), so the people who can help are told
   (`agent_hub.attention.store`, step 4);
2. task `failed` → by the main session's reason (`FAILED_REASONS`, default `blocked/session_failed`; ref: the session);
   while the hub also gave up waking it for an open pull request (`Inputs.pulls_unfinished`, rule 6), a `blocked`
   record says that beside its reason (`Attention.need`, served as `pulls_unfinished`, ADR-1517 section 10);
2a. the main session is live (not `stopped`/`failed`) and waits (while another part of the task works, or the hub cannot
   know about a part, only the `needs_decision` records of this rule count; the wait itself stands in the task's
   `waits`, ADR-4759):
   a. it is held by the urgency rule (ADR-1148 section 7: an open row of `hub.urgency_hold`, read only while the
      switch `urgency_quota_pause` is on, `Inputs.main_held`) → `needs_decision/credit_empty` (ref: the session) while
      the org's credit is exhausted (credit first, ADR-081 section 4 point 6), else `blocked/urgency_hold` (ref: the
      session); neither carries `wait_until` - the `until` of a held order is the hub's next look, no time the task
      continues. The hold comes before the quota wait of b: the hub writes the wait of a held order into the session
      (`wait_until`) and the runner suspends it with `model_quota_exhausted`, and a wait of the session's own ends the
      hold (cause `quota_wait`), so a quota wait that is shown is never the hold's. An open question (rule 3a) comes
      before `blocked/urgency_hold` as before a quota wait, while `credit_empty` of a held session stays before it;
   b. otherwise it waits for model quota - a wait time set (a `suspended` transition with `model_quota_exhausted` or
      the item `session_wait`, any live state including the start chain; the hub's order writes and clears it,
      `agent_hub.models.moves.wait`), or `suspended` with that reason while its current access order still waits (an
      order without an access, whose wait the hub keeps in no `wait_until`) → `needs_decision/quota_choice` (ref: the
      session) when DFX access would be available (`dfx_choice`), the task has no consent yet and the org's credit is
      not exhausted, else `blocked/quota_wait` (ref: the session; before 2026-12-01 `working/quota_wait`, so a task
      waiting two hours for quota counted as "In progress"); both carry the session's `wait_until`. A cleared wait
      gives the other rules back. The runner waits while no access the session may use is usable
      (`agent_runner.model.operator`) or while the hub orders a wait although one is (the urgency rule of a, ADR-1148
      section 4); a quota wait keeps its record also while the credit is used up (ADR-1148 section 10 point 1);
   c. a session still `suspended` with that reason after its wait was lifted waits for nothing (its next prompt
      resumes it; 2026-12-19: such tasks showed "Paused" while their prompts waited), unless the org's credit is used
      up, which keeps it suspended on the device (credit first, ADR-081 section 4 point 6) →
      `needs_decision/credit_empty` (ref: the session);
2b. an operation of the task is a send the hub holds until a person confirms it (`Inputs.confirm_by`: a wait
   `confirmation` in `hub.task.waits`, ADR-4759) → `needs_decision/confirmation` (ref: the user who decides, who need
   not be the task's owner) with the end of the hold as `wait_until`, also while another part of the task works or is
   unknown: only that person ends the wait early. The `needs_decision` records of rule 2a come before it, a quota wait
   or a hold by urgency does not;
3. a. the task has an open question (`Inputs.asked`, read by `store.read_inputs_all`): a `human.question` /
      `human.approval` of one of its main sessions that `succeeded` (`QUESTION_TYPES`) after the last input of a
      person and was not asked in the turn the main session works in now → `needs_decision/question` /
      `needs_decision/approval`; turns the platform starts itself (a subagent's finish, a notice) do not end it, only
      a person's input does - a prompt or a turn typed into the pane (ADR-076 addendum 2026-12-14); it comes before
      every record of rules 2 to 6 (a prompt to a failed task starts its next main session) except one of
      `BEFORE_ANSWER`, which needs another decision before the answer can run, and that of rule 2b, which ends in
      minutes;
   b. the main session is not `working` and the newest operation of its last turn that matters (`Inputs.last_turn`)
      ended `rejected`, `denied`, `failed` or `expired` (`REFUSED_STATES`) with a blocking error code
      (`BLOCKING_CODES`) and no later operation of the same type of the task `succeeded` (`Operation.superseded`)
   (ref: the operation);
3c. task `pending` (ADR-4759: no part of it works and one waits for something other than a person,
   `agent_hub.sessions.work`) → `pending/<cause>` of the oldest wait, with its known end as `wait_until`; task
   `unknown` → `unknown/device_silent` (the device that carries a part does not answer) or `unknown/test_unreported`
   (the runner of a test does not say whether it runs); neither names an object, and `since` is when the wait began,
   the device went away or the test was requested;
3d. task `idle`, or `pending` for nothing but the continuation of a refused turn, and a subagent with something left
   to do waits for a model access that does not exist - a deleted credential, a refused sign-in -
   (`Inputs.access_missing_since`, ADR-4686) → `blocked/model_access_missing` (ref: the main session) with `since` the
   beginning of that wait and no time: it goes on by itself only once an access serves it, which a person must
   provide; else the platform continues a turn the model provider refused - the runner by the hub's schedule, or the
   hub (`agent_hub.sessions.model_wake`) - at a known time (`Inputs.retry_until`) → `blocked/model_retry`
   (`MODEL_RETRY`, ADR-4686) with that time and `since` the stop: "Paused" and never "In progress", for
   `agent_hub.sessions.work.RETRY_STARTS` past its time, while the turn starts. Such a task is `pending` with the
   reason `model_retry`; the hub's continuation finds it in that state as well
   (`agent_hub.sessions.derive.stands_still`), and the inputs name it `idle` with the class of its stop. A subagent
   without an access and an instruction that waits behind a subagent that stands still are no wait that goes on by
   itself (`agent_hub.sessions.derive.instruction_waits_sql`), so the task is `idle` and this rule or rule 6 names
   what holds it;
4. task `scheduling` → a waiting reason of `SCHEDULING_REASONS` (KOR-41) → its record, except `device_offline`
   (`WG_DEVICE_REASONS`), which yields to a missing assignment; else no active device assigned to the workgroup →
   `needs_decision/device_missing`; otherwise the reason's record or `pending/queued`;
5. task `starting` → `pending/starting`; task `working` (ADR-4759: a turn of it runs or a machine is busy with an
   operation of it) → a machine is busy with an operation → `working/operation`, no session of depth 0 `working` but a
   subagent → `working/subagents`, else `working/working`;
6. task `idle` → a main session reason of `IDLE_REASONS` → its record (ref: the session); a task without a main session
   that waits as `todo` for another person than its owner (`Inputs.assigned_to`, ADR-351) → `needs_decision/assigned`
   (ref: the user it is assigned to); a task whose reason is a stop by the model provider
   (`agent_hub.sessions.derive.MODEL_STOP_REASONS`, ADR-4581: a live session of it ended its last turn because the
   provider refused the request, and no continuation is due, rule 3d) →
   `needs_decision/model_refused` (ref: the main session): no continuation is known - after a refused sign-in or once
   the platform gave up none is planned, from a device that fell silent the hub does not know -, so it waits for a
   person, who signs in again or looks at it (KONZEPT E-106, ADR-4686; before `blocked/model_refused`), except that a
   stop the runner continues (`CONTINUED_STOPS`) on a device known to be silent (`Inputs.pulls_unheard`) is
   `blocked/pulls_unheard`; a task whose instruction waits for a suspended subagent until a used-up model quota is free
   and whose state names no wait for it (`Inputs.instruction_until`) → `blocked/quota_wait` (ref: the main session)
   with that time; a task whose main session the hub could not wake for the end of a step it waited for
   (`Inputs.wake_undelivered`, ADR-4685: the hub's attempts are used up, nothing proves since that the session was told
   and it began no turn since but those of the platform's prompts) →
   `blocked/wake_undelivered` (ref: the main session); a task whose live main session is being woken for the end of a
   step (`Inputs.wake_since`, ADR-4685: the hub's attempts still run) → `blocked/wake_pending` (ref: the main session),
   or `blocked/wake_unknown` while the session's device is offline or retired, since nobody knows then what the session
   does (KONZEPT E-106: a wait is neither work nor an end, and has its own reason with its cause and its beginning -
   the `since` of both is the end of the step; both end by themselves, so neither notifies anybody, `QUIET_WAITS`);
   a task with a link in a stored conflict that no session was told of past the
   bound (`Inputs.conflict_untold`, ADR-608 amendment of 2026-12-12: the bound is 15 minutes; a link nobody read
   claims no conflict and stays on the link) → `blocked/conflict_untold` (ref: the main
   session, if any); a task the hub's supervision escalated under the newest input of a person
   (`Inputs.pulls_unfinished`, ADR-1490: a pull request it changed for that input lacks a clean review of its head, and
   a wake of the session did not finish it, or ADR-4681: to-dos of it stay open after its wakes), or whose wakes the
   guard of open pull requests used up (ADR-1517 section 10) → `blocked/pulls_unfinished` (ref: the main session); a
   task whose main session's device does not take a notice of that guard (`Inputs.pulls_unheard`) →
   `blocked/pulls_unheard` (ref: the main session); a task with a pull
   request of its own that is neither merged nor closed (HOT-53: `hub.pr_link` with a session and no `outcome`) → what
   the pull request furthest from its merge lacks (`Inputs.pull`, `agent_hub.attention.pulls`): `needs_decision/merge`
   only when every one of them fulfils its merge conditions at its head and a person's merge is all that is missing,
   else `done/pull_*` (`PULL_LACKS`: nobody is asked, the task's agent, the hub or another person has the next step);
   neither has a ref, the entry names its pull requests itself; a task without a main session that the hub is to start
   for the repair of an ignored row (`Inputs.repair_since`, ADR-5456) → `pending/repair_place` (`REPAIR_PLACE`) with
   `since` the time its job stored; any other task that never had a main session (a captured task nobody started) →
   `done/unstarted` (HOT-53: no agent ever worked on it, so no result is ready); a task whose live
   main session holds a prompt no turn took yet (`Inputs.prompt_waits`, ADR-4783) → `pending/device` (`PROMPT_WAITS`):
   the next turn is on its way, so what the last one left is neither a result nor an unproven end; a task that rested
   15 minutes and whose end the hub cannot prove (`UNPROVEN`, ref: the main session): nobody checked the end of its
   turn (`Inputs.end_unchecked`) → `blocked/end_unchecked`; one with an early stop nothing settled since
   (`Inputs.ended_early`, ADR-4681 section 7) → `blocked/ended_early` (ref: the main session); its last turn left an
   operation or a subagent at work (`Inputs.result_unread`) → `blocked/result_unread`, a close
   would maybe cost files or a text (`Inputs.unsaved`, ADR-4681 section 8) → `blocked/pull_missing`,
   `blocked/terminal_open`, `blocked/files_unsaved` or `blocked/files_unknown`; otherwise `done/idle`.

The mappings are tables: a later package adds a reason by a row here and in `contracts/enums/attention.json` (the
contract test compares `CATEGORIES` with the enum). Only `needs_decision` and `blocked` records carry a ref; a record
of `working`, `pending`, `unknown` or `done` names no object (a phase change inside them is no new occasion).

The overview of the open tasks (`OVERVIEW`, `overview_of`) reads only these records: `working` is "In progress",
`pending` "Waiting" (it goes on by itself), `unknown` "Unknown", `needs_decision` "Waiting for a person", `blocked` and
every `done` record but `done/closed` "No agent"; `done/closed` is not open. Nothing that waits lies in `working`
(KONZEPT E-106).

The situation of an open task (`SITUATIONS`, `situation_of`; HOT-53, ADR-387 section 4) splits these overviews into what
really is the matter, one situation per record: `answer` (a question or an approval waits for its person), `person` (a
task assigned to a person who has not begun), `merge` (its pull requests are finished and wait for a person's merge),
`decision` (another decision of a person: a connection, credit, a device, model quota, a held send, a model provider
that refuses), `stuck` (every
other `blocked` record: somebody must push it, or its end is not proven, `UNPROVEN`), `paused` (`blocked/quota_wait`: it
waits for model quota and continues by itself, the card's "Paused"; `blocked/model_retry`: the platform continues a
refused turn at a known time; `blocked/urgency_hold`: the urgency rule holds it
while its organization's free subscription quota is low, ADR-1148; `blocked/wake_pending` and `blocked/wake_unknown`:
its agent is being woken for the end of a step, ADR-4685), `pull` (`done/pull_*`: its pull request lacks something other
than a person's merge, which the reason names), `result` (`done/idle`: the agent ended its turn, nothing is open, nobody
booked it done), `todo` (`done/unstarted`: nobody started an agent on it), `pending`, `unknown` and `working`. Each lies
in exactly one overview, so the start page, the task overview and the tools count the same tasks.

The task state of the web client's design DFX Work (`WORK_STATES`, `work_state_of`) joins both for every record:
`merge` (the situation), `waiting`, `working`, `pending`, `unknown` and `noagent` (the rest of each overview) and `done`
(`done/closed`).

What the clients show of a record is computed here as well, once (move of 2026-12-04, contracts/changes/
ATTENTION-STATE.md): the one state word of the task (`agent_state`, `AGENT_STATES`) with the kind of its "since" line
(`SINCE_KINDS`), the next step a person may take (`next_action`, `NEXT_ACTIONS`; `waiting_action` for a task that waits
for a place to run) and the person the record waits for (`waits_for`, the list filter `mine`). The clients map these
values to their words and derive none of them.

What the hub itself does next with the task (`hub_next`, `HUB_NEXT`, ADR-4783) needs the inputs too, so it is derived
with the record and stored beside it (`agent_hub.attention.store`), never while a request is answered.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from types import MappingProxyType
from typing import Any
from uuid import UUID

from agent_hub.sessions.derive import MODEL_STOP_REASONS
from agent_hub.sessions.work import (
    CAUSES,
    CONFIRMATION,
    CONTINUED_STOPS,
    DEVICE,
    DEVICE_SILENT,
    QUEUED,
    STARTING,
    TEST_UNREPORTED,
    UNKNOWNS,
)
from agent_hub.sessions.work import MODEL_RETRY as RETRY

NEEDS_DECISION, BLOCKED, WORKING, DONE = "needs_decision", "blocked", "working", "done"
PENDING, UNKNOWN = "pending", "unknown"
"""The task waits for something other than a person, and the hub cannot know what it does (ADR-4759)."""
GOES_ON = tuple(cause for cause in CAUSES if cause not in (CONFIRMATION, RETRY))
"""The reasons of a record of the category `pending`: the causes of a wait that is no person's, without two. The one
for a person's confirmation is a reason of `needs_decision` (rule 2b). The one for the next try after a refusal of the
model provider makes its task `pending` like every other wait (ADR-4759 section 5), but the record of that task is
`blocked/model_retry` (rule 3d, ADR-4686)."""
REPAIR_PLACE: tuple[str, str] = (PENDING, "repair_place")
"""Rule 6 (ADR-5456, KONZEPT E-106): the hub is to start the task because it repairs an ignored row of a repository's
list, and only a few such tasks of an organization work at the same time. It waits for a place among them, not for a
computer, so its cause is none of ADR-4759, which name what a session or an operation waits for."""
ASCENDING, DESCENDING = "since_asc", "since_desc"
PULL_LATE = (
    "pull_late_silent",
    "pull_late_change_unread",
    "pull_late_merge_unknown",
    "pull_late_carry_pending",
    "pull_late_light_missing",
    "pull_late_review2_unread",
)
"""The hub did not start the review or the light checks of a pull request in time: one reason per cause of
`agent_hub.coordinator.machine.LATE_CAUSES`, in the order of the steps to the merge."""
PULL_REPEATS = ("pull_many_rounds", "pull_job_again")
"""What repeats without an end on a pull request the hub leads: one reason per word of
`agent_hub.coordinator.machine.REPEATS`."""
PULL_LACKS = (
    *PULL_LATE,
    *PULL_REPEATS,
    "pull_draft",
    "pull_conflict",
    "pull_checks_red",
    "pull_review_defects",
    "pull_review_missing",
    "pull_checks_missing",
    "pull_checks_running",
    "pull_person",
    "pull_held",
    "pull_undecided",
    "pull_unread",
    "pull_hub_merge",
)
"""Rule 6: what an open pull request of an idle task lacks when it does not wait for a person's merge, the furthest
from its merge first (`agent_hub.attention.pulls` finds the code): the hub did not start its review or its light checks
in time (an error of the hub, so it stands before everything the task's agent does), its rounds or its job repeat
without an end, it is a draft, conflicts, has a failed check, a
review with defects, a missing review, checks that did not run or still run, waits for a named person, is held by
another condition, has no decision of the hub yet, is not read by the hub, or lacks nothing and the hub merges it."""
CATEGORIES: Mapping[str, tuple[str, tuple[str, ...]]] = MappingProxyType(
    {
        NEEDS_DECISION: (
            ASCENDING,
            (
                "question",
                "approval",
                "connection_missing",
                "credit_empty",
                "device_missing",
                "quota_choice",
                "assigned",
                "merge",
                "model_refused",
                CONFIRMATION,
            ),
        ),
        BLOCKED: (
            DESCENDING,
            (
                "session_failed",
                "guest_error",
                "device_unreachable",
                "model_access_missing",
                "no_capacity",
                "operation_refused",
                "device_failed",
                "limit_reached",
                "vm_set_aside",
                "quota_wait",
                "skills_unavailable",
                "conflict_untold",
                "urgency_hold",
                "pulls_unfinished",
                "wake_undelivered",
                "wake_pending",
                "wake_unknown",
                "pulls_unheard",
                "model_retry",
                "ended_early",
                "end_unchecked",
                "result_unread",
                "pull_missing",
                "terminal_open",
                "files_unsaved",
                "files_unknown",
            ),
        ),
        WORKING: (DESCENDING, ("working", "operation", "subagents")),
        PENDING: (DESCENDING, (*GOES_ON, REPAIR_PLACE[1])),
        UNKNOWN: (DESCENDING, UNKNOWNS),
        DONE: (DESCENDING, ("idle", "closed", "unstarted", *PULL_LACKS)),
    }
)
"""Category → (list order, reasons): a copy of `contracts/enums/attention.json` (a test compares them)."""
OCCASIONS = frozenset({NEEDS_DECISION, BLOCKED})
"""Categories in which a change of reason or ref is a new occasion (`seq`, notifications)."""

Outcome = tuple[str, str]
FAILED_REASONS: Mapping[str, Outcome] = MappingProxyType(
    {
        "budget_exceeded": (NEEDS_DECISION, "credit_empty"),
        "credit_exhausted": (NEEDS_DECISION, "credit_empty"),
        "unassigned": (NEEDS_DECISION, "device_missing"),
        "model_access_unavailable": (BLOCKED, "model_access_missing"),
        # the task's pinned combination cannot run (ADR-1027): no record, no relay, or the feature is off
        "combination_unavailable": (BLOCKED, "model_access_missing"),
        "device_offline": (BLOCKED, "device_unreachable"),
        "device_shutdown": (BLOCKED, "device_unreachable"),
        "vm_start_failed": (BLOCKED, "guest_error"),
        "guest_unreachable": (BLOCKED, "guest_error"),
        "sandbox_failed": (BLOCKED, "guest_error"),
        "capacity_exhausted": (BLOCKED, "no_capacity"),
        # the workgroup's VM could not be started again and no replacement could be made (HOT-34): said as it is
        "vm_set_aside": (BLOCKED, "vm_set_aside"),
        # the organization's skill source could not be used (ADR-433 section 5): an admin must look at the source
        "skills_unavailable": (BLOCKED, "skills_unavailable"),
    }
)
FAILED_DEFAULT: Outcome = (BLOCKED, "session_failed")
QUESTION_TYPES: Mapping[str, Outcome] = MappingProxyType(
    {"human.question": (NEEDS_DECISION, "question"), "human.approval": (NEEDS_DECISION, "approval")}
)
SUCCEEDED = "succeeded"
REFUSED_STATES = frozenset({"rejected", "denied", "failed", "expired"})
BLOCKING_CODES: Mapping[str, Outcome] = MappingProxyType(
    {
        "github_not_connected": (NEEDS_DECISION, "connection_missing"),
        "budget_exceeded": (NEEDS_DECISION, "credit_empty"),
        "credit_exhausted": (NEEDS_DECISION, "credit_empty"),
        **dict.fromkeys(
            (
                "rights_denied",
                "repo_not_accessible",
                "repo_read_only",
                "repo_not_allowed",
                "branch_protected",
                "secret_detected",
                "model_not_allowed",
            ),
            (BLOCKED, "operation_refused"),
        ),
        # a subagent limit of the hub's settings (ADR-088 section 2): the operator can raise it
        "limit_exceeded": (BLOCKED, "limit_reached"),
    }
)
SCHEDULING_REASONS: Mapping[str, Outcome] = MappingProxyType(
    {
        # waiting for a device (03-api.md section 4.6.2, KOR-41): someone must provide or reach one
        "no_device": (NEEDS_DECISION, "device_missing"),
        "platform_access_required": (NEEDS_DECISION, "device_missing"),
        # no device of the workgroup runs the task's pinned program (ADR-1027): someone must provide one
        "combination_unavailable": (NEEDS_DECISION, "device_missing"),
        "device_offline": (BLOCKED, "device_unreachable"),
        "placement_offline": (BLOCKED, "device_unreachable"),
        "credit_exhausted": (NEEDS_DECISION, "credit_empty"),
        # the main session's device failed (ADR-087): it continues there or on another device by itself
        "device_failed": (BLOCKED, "device_failed"),
        # the platform starts the failed session again by itself (ADR-371): nobody must act yet
        "recovering": (PENDING, STARTING),
        # waiting for capacity or for the key of an organization device: quiet, it goes on by itself
        "capacity_exhausted": (PENDING, QUEUED),
        "wg_vm_limit": (PENDING, QUEUED),
        "placement_full": (PENDING, QUEUED),
        "keys_pending": (PENDING, QUEUED),
        # no device reports a fresh load measurement (ADR-819 section 6): placed with the next heartbeat that does
        "load_unknown": (PENDING, QUEUED),
        # the task's model is chosen and no device runs it yet (ADR-641 section 2 as amended): placed by itself once a
        # device announces `task.model`, as `load_unknown` once a device reports; the task page names the reason
        "device_outdated": (PENDING, QUEUED),
    }
)
WG_DEVICE_REASONS = frozenset({"device_offline"})
"""Waiting reasons about the devices assigned to the workgroup itself (checked after the assignment)."""
IDLE_REASONS: Mapping[str, Outcome] = MappingProxyType(
    {"budget_exceeded": (NEEDS_DECISION, "credit_empty"), "credit_exhausted": (NEEDS_DECISION, "credit_empty")}
)
BEFORE_ANSWER = frozenset({"credit_empty", "device_missing", "quota_choice"})
"""Rule 3a (ADR-076 addendum 2026-12-14): the `needs_decision` reasons of every other rule that come before an open
question - credit, a device, model quota: without them the answer cannot run."""
ASSIGNED: Outcome = (NEEDS_DECISION, "assigned")
"""Rules 1a (ADR-2911) and 6 (ADR-351): a task captured for a person waits for that person (ref kind `user`)."""
CONFIRMATION_ASKED: Outcome = (NEEDS_DECISION, CONFIRMATION)
"""Rule 2b (ADR-4759): a send of the task waits for the confirmation of a person (ref kind `user`)."""
NAMED_PERSON = (ASSIGNED[1], CONFIRMATION_ASKED[1])
"""The reasons of `needs_decision` whose record waits for the person its ref names, not for the task's owner."""
IDLE = "idle"
"""Rule 6: the agent ended its turn and nothing is open."""
UNSTARTED = "unstarted"
"""Rule 6 (HOT-53): a task that never had a main session - nobody started an agent on it."""
MERGE: Outcome = (NEEDS_DECISION, "merge")
"""Rule 6 (HOT-53): every open pull request of an idle task fulfils its merge conditions at its head, and a person's
merge is all that is missing."""
CONFLICT_UNTOLD: Outcome = (BLOCKED, "conflict_untold")
"""Rule 6 (ADR-608 amendment of 2026-12-12): an idle task with a link in a stored conflict that no session was told of
past the bound (`agent_hub.contexts.watch.tasks_untold`); the link names why. A link nobody read claims no conflict
and does not make it. It comes before the merge: a conflicting pull request cannot be merged."""
PULLS_UNFINISHED: Outcome = (BLOCKED, "pulls_unfinished")
"""Rule 6 (ADR-1490): an idle task whose main session stopped with pull request work of the newest instruction of a
person unfinished, and which the hub's wake did not get going; it comes before the merge: such a pull request is not
ready to be merged. It also holds once the guard of open pull requests used up its wakes for one of the task's (ADR-1517
section 10)."""
PULLS_UNHEARD: Outcome = (BLOCKED, "pulls_unheard")
"""Rule 6 (ADR-1517 section 10): an idle task whose open pull request the guard of open pull requests has a notice for
that the device of its main session does not take. Nobody was woken, so it says nothing about the agent: whether it
still works is unknown since the silence began, which is the record's `since`. An agent that stopped after it was woken
(`PULLS_UNFINISHED`) comes before it."""
NO_AGENT_STEP = frozenset({MERGE[1], "pull_hub_merge", "pull_person"})
"""What the pull requests of a task lack once the used-up wakes of the guard of open pull requests and its untaken
notices say nothing any more (ADR-1517 section 10): no agent has the next step, so the record names who has it instead
of `pulls_unfinished` or `pulls_unheard`."""
MODEL_REFUSED: Outcome = (NEEDS_DECISION, "model_refused")
"""Rule 6 (ADR-4581, ADR-4759): an idle task of which a live session ended its last turn because the model provider
refused the request (the task's reason is one of `agent_hub.sessions.derive.MODEL_STOP_REASONS`) and no continuation of
the platform is known (a due one makes the task `pending`), so it waits for a person - who signs in again after a
refused sign-in, or looks at a refusal the platform gave up on or whose device fell silent: whether that device goes
on, the hub does not know (KONZEPT E-106). It comes before the pull requests of the task: what they lack waits for the
agent that stands still."""
ACCESS_MISSING: Outcome = (BLOCKED, "model_access_missing")
"""Rules 2 and 3d: the main session failed, or a subagent stands still, because no model access exists for it."""
ENDED_EARLY: Outcome = (BLOCKED, "ended_early")
"""Rule 6 (ADR-4681 section 7): the early-stop check found that a turn of an idle task ended with a plain-text question,
an announced step or open work, and no turn finished that work since, for example because the next one only answered a
question: the hub does not close it, and somebody must push it."""
END_UNCHECKED: Outcome = (BLOCKED, "end_unchecked")
"""Rule 6 (ADR-4681 section 7): the guest reported neither an early stop of the task's last turn nor that it checked
the end of that turn, so whether the work is finished is unknown, and the hub does not call its result delivered."""
RESULT_UNREAD: Outcome = (BLOCKED, "result_unread")
"""Rule 6 (ADR-4681 section 2): an operation or a subagent of the task was still at work when its last turn ended, and
no turn followed: the agent has not read that result, and the wake for it may still come."""
UNSAVED: tuple[str, ...] = ("pull_missing", "terminal_open", "files_unsaved", "files_unknown")
"""Rule 6 (ADR-4681 section 8): what a close of the task may lose, in the words of
`agent_hub.tasks.pending.unsaved_sql`."""
UNPROVEN: tuple[str, ...] = (END_UNCHECKED[1], RESULT_UNREAD[1], *UNSAVED)
"""The `blocked` reasons of a resting task whose end the hub cannot prove, so it keeps the task open. They are no
result: their state word is `unknown` and they count as `stuck`. A device that proves no end is the usual case until it
is updated, so they start no notification (`agent_hub.attention.store`)."""
RESTS: tuple[str, ...] = (IDLE, ENDED_EARLY[1], *UNPROVEN)
"""The reasons of an idle task of which rule 6 names no pull request."""
RESTING: frozenset[Outcome] = frozenset({(DONE, IDLE), ENDED_EARLY, *((BLOCKED, reason) for reason in UNPROVEN)})
"""The records of `RESTS`."""
WAKE_UNDELIVERED: Outcome = (BLOCKED, "wake_undelivered")
"""Rule 6 (ADR-4685): a step the idle task waited for ended, and the hub could not wake its main session for it within
its attempts (`agent_hub.notifications.steps`); the reason is stored on the ping. A late acknowledgement, a read of the
step or the next turn that no prompt of the platform began ends it."""
WAKE_PENDING: Outcome = (BLOCKED, "wake_pending")
"""Rule 6 (ADR-4685, KONZEPT E-106): a step the idle task waited for ended, and the hub is waking its main session for
it. No agent works yet and the task is not finished: a wait of its own, which ends when the session's device confirms
the wake or, once the attempts are used up, as `WAKE_UNDELIVERED`. A turn the hub heard of since does not end it: it may
be one of before the wake."""
WAKE_UNKNOWN: Outcome = (BLOCKED, "wake_unknown")
"""The same while the device of the main session is offline or retired: whether the agent works is unknown."""
WAKES = frozenset({WAKE_PENDING, WAKE_UNKNOWN})
"""The wait for the wake of an agent, which begins with the end of the step the agent is woken for
(`Inputs.wake_since`)."""
PROMPT_WAITS: Outcome = (PENDING, DEVICE)
"""Rule 6 (ADR-4783, KONZEPT E-106): the task rests and its main session holds a prompt that its computer has not handed
to the agent yet. The task goes on by itself with it, so it is no result, and no step of it ended, so it is no
`WAKE_PENDING`. It is the cause `device` of ADR-4759, the wait for a computer to take the work."""
MODEL_QUOTA = "model_quota_exhausted"
SUSPENDED = "suspended"
ENDED = frozenset({"stopped", "failed"})
QUOTA_CHOICE: Outcome = (NEEDS_DECISION, "quota_choice")
QUOTA_WAIT: Outcome = (BLOCKED, "quota_wait")
"""No agent works while the main session waits for model quota: never "In progress" (2026-12-01)."""
URGENCY_HOLD: Outcome = (BLOCKED, "urgency_hold")
"""Rule 2a a (ADR-1148 section 7): the urgency rule holds the main session while the free subscription quota of its
organization is below the threshold of the task's urgency; it continues by itself, at once with a higher urgency whose
threshold the figure reaches, and always with `urgent`."""
CREDIT_EMPTY: Outcome = (NEEDS_DECISION, "credit_empty")
"""Rule 2a a: a held task whose organization's credit is used up shows the credit first (ADR-081 section 4 point 6)."""
BEFORE_4759 = frozenset(
    {
        (WORKING, "queued"),
        (WORKING, "starting"),
        (WORKING, "github_wait"),
        (WORKING, "model_retry"),
        (BLOCKED, "model_refused"),
    }
)
"""Records a hub before ADR-4759 stored and this one never derives: `attention.recheck` derives them again."""
MODEL_RETRY: Outcome = (BLOCKED, RETRY)
"""The platform continues by itself at `wait_until` a turn a refusal of the model provider ended (FIX-02 amendment
2026-12-11, ADR-4686). Nothing works until then: a wait with its cause and its beginning, never "In progress" (KONZEPT
E-106). The task is `pending` with that cause; its record (rule 3d) stays the one of ADR-4686."""
QUIET_WAITS = frozenset({WAKE_PENDING, WAKE_UNKNOWN, MODEL_RETRY})
"""Records of a wait that ends by itself: no occasion of theirs notifies a person (`agent_hub.attention.store`), wakes
an orchestrator (`agent_hub.orchestration.events`) or closes the task (`agent_hub.tasks.completion`)."""
PAUSED_REASONS = (QUOTA_WAIT[1], URGENCY_HOLD[1], *sorted(reason for _category, reason in QUIET_WAITS))
"""The `blocked` reasons of a task that goes on by itself: the situation and the state word `paused`."""
RUNNING_OPERATION_STATES = ("accepted", "executing")
WG_WIDE = frozenset({"device_missing", "device_unreachable", "no_capacity", "device_failed"})
"""Reasons that concern a whole workgroup (one notification per owner, workgroup and reason, ADR-076 section 5)."""
CLOSED = "closed"
OVERVIEW_WORKING, OVERVIEW_WAITING, OVERVIEW_NO_AGENT = "working", "waiting", "no_agent"
OVERVIEW_PENDING, OVERVIEW_UNKNOWN = "pending", "unknown"
OVERVIEW: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        # an agent works: a turn of it runs, or a machine is busy with an operation of it
        OVERVIEW_WORKING: (WORKING,),
        # nothing works and nobody is asked: a start, a place, an operation or a provider is waited for, and the task
        # goes on by itself
        OVERVIEW_PENDING: (PENDING,),
        # the device that carries the work does not answer
        OVERVIEW_UNKNOWN: (UNKNOWN,),
        # a person must answer, approve or decide (a question, an approval, a connection, credit, a device, quota)
        OVERVIEW_WAITING: (NEEDS_DECISION,),
        # no agent works and nobody is asked: the session failed, ended or waits for model quota or for the next try
        # after a refusal (with the time it continues), the task lies idle and is not closed
        OVERVIEW_NO_AGENT: (BLOCKED, DONE),
    }
)
"""The overview of the open tasks (the start page's numbers): overview → the categories it counts. Every record
falls into exactly one overview except `done/closed` (a closed task is not open); see `overview_of`."""
SITUATION_ANSWER, SITUATION_PERSON, SITUATION_MERGE, SITUATION_DECISION = "answer", "person", "merge", "decision"
SITUATION_STUCK, SITUATION_PAUSED = "stuck", "paused"
SITUATION_PULL, SITUATION_RESULT, SITUATION_TODO, SITUATION_WORKING = "pull", "result", "todo", "working"
SITUATION_PENDING, SITUATION_UNKNOWN = "pending", "unknown"
SITUATIONS: Mapping[str, tuple[str, tuple[str, ...] | None]] = MappingProxyType(
    {
        # in the order of the start page: what a person must do first
        SITUATION_ANSWER: (NEEDS_DECISION, ("question", "approval")),
        SITUATION_PERSON: (NEEDS_DECISION, (ASSIGNED[1],)),
        SITUATION_MERGE: (NEEDS_DECISION, (MERGE[1],)),
        SITUATION_DECISION: (NEEDS_DECISION, None),
        SITUATION_STUCK: (BLOCKED, None),
        SITUATION_PAUSED: (BLOCKED, PAUSED_REASONS),
        SITUATION_PULL: (DONE, PULL_LACKS),
        SITUATION_RESULT: (DONE, None),
        SITUATION_TODO: (DONE, (UNSTARTED,)),
        SITUATION_UNKNOWN: (UNKNOWN, None),
        SITUATION_PENDING: (PENDING, None),
        SITUATION_WORKING: (WORKING, None),
    }
)
"""The situations of the open tasks (module docstring): situation → (category, its reasons; None: every other reason of
the category). Every record of an open task has exactly one situation (`situation_of`)."""
SITUATION_OVERVIEW: Mapping[str, str] = MappingProxyType(
    {
        SITUATION_ANSWER: OVERVIEW_WAITING,
        SITUATION_PERSON: OVERVIEW_WAITING,
        SITUATION_MERGE: OVERVIEW_WAITING,
        SITUATION_DECISION: OVERVIEW_WAITING,
        SITUATION_STUCK: OVERVIEW_NO_AGENT,
        SITUATION_PAUSED: OVERVIEW_NO_AGENT,
        SITUATION_PULL: OVERVIEW_NO_AGENT,
        SITUATION_RESULT: OVERVIEW_NO_AGENT,
        SITUATION_TODO: OVERVIEW_NO_AGENT,
        SITUATION_UNKNOWN: OVERVIEW_UNKNOWN,
        SITUATION_PENDING: OVERVIEW_PENDING,
        SITUATION_WORKING: OVERVIEW_WORKING,
    }
)
"""The overview each situation lies in (a test proves it agrees with `OVERVIEW`)."""
WORK_MERGE, WORK_WAITING, WORK_WORKING, WORK_NO_AGENT, WORK_DONE = "merge", "waiting", "working", "noagent", "done"
WORK_PENDING, WORK_UNKNOWN = "pending", "unknown"
WORK_STATES = (WORK_MERGE, WORK_WAITING, WORK_WORKING, WORK_PENDING, WORK_UNKNOWN, WORK_NO_AGENT, WORK_DONE)
"""The task states of the web client's design DFX Work (06-web.md section 5.1a), in its order: `merge` (the
situation `merge`: an idle task whose own pull requests wait for a person's merge), `waiting` (every other record of the
overview `waiting`: a person must answer, approve or decide), `working` (the overview `working`: an agent works),
`pending` (the overview `pending`: the task waits for something other than a person, e.g. a place or a start),
`unknown` (the overview `unknown`: the device that carries the work does not answer), `noagent` (the overview
`no_agent`: no agent works and nobody is asked, the task is not closed) and `done` (`done/closed`). Every record lies in
exactly one of them (`work_state_of`)."""
WORK_OF_OVERVIEW: Mapping[str, str] = MappingProxyType(
    {
        OVERVIEW_WAITING: WORK_WAITING,
        OVERVIEW_WORKING: WORK_WORKING,
        OVERVIEW_PENDING: WORK_PENDING,
        OVERVIEW_UNKNOWN: WORK_UNKNOWN,
        OVERVIEW_NO_AGENT: WORK_NO_AGENT,
    }
)
"""The task state of each overview's records outside the situation `merge` (`work_state_of`)."""


AGENT_STATES: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        NEEDS_DECISION: MappingProxyType({ASSIGNED[1]: "assigned", MERGE[1]: "merge", "": "question"}),
        # `blocked/pulls_unheard`: nobody knows whether the agent failed, so it is never called so (KONZEPT E-106)
        BLOCKED: MappingProxyType(
            {
                # the session stands still until the platform goes on with it (P1 of 2026-12-22: a task refused with a
                # `429` must not say `working` while nothing runs)
                **dict.fromkeys(PAUSED_REASONS, "paused"),
                **dict.fromkeys((PULLS_UNHEARD[1], *UNPROVEN), "unknown"),
                "": "failed",
            }
        ),
        DONE: MappingProxyType(
            {CLOSED: "closed", UNSTARTED: "none", **dict.fromkeys(PULL_LACKS, "pull"), "": "result"}
        ),
        # the reasons beside the default are records a hub before ADR-4759 stored (`BEFORE_4759`), and
        # `working/quota_wait` one of before 2026-12-01: they read as what they are until they are derived again
        WORKING: MappingProxyType(
            {
                "queued": "starting",
                "starting": "starting",
                "github_wait": "waits",
                "quota_wait": "paused",
                "model_retry": "paused",
                "": "working",
            }
        ),
        PENDING: MappingProxyType(
            {
                QUEUED: "starting",
                STARTING: "starting",
                "quota_wait": "paused",
                "urgency_hold": "paused",
                "": "waits",
            }
        ),
        UNKNOWN: MappingProxyType({"": "unknown"}),
    }
)
"""The one state word of a task (06-web.md section 4.0, "One state per card"): category → reason → state, `""` every
other reason of the category. The words are `working` (an agent works, also while a machine is busy with an action of it
or its helpers work), `waits` (it waits for something other than a person: a test's place, checks, a mail, the GitHub
quota), `unknown` (its device does not answer, so nobody knows whether the agent still works), `result` (the agent ended
its turn), `question` (a person must answer, approve or decide), `merge` (its pull requests are finished and wait for a
person's merge), `pull` (a pull request of it lacks something else, which the clients name by the reason), `assigned`
(it waits for its person), `starting` (it waits for a computer or starts), `failed` (stuck; a refusal of the
model provider nothing continues is a `question`, ADR-4686), `paused` (it waits for model quota, the platform
continues a turn a model refusal ended at a known time, the urgency rule holds it, or its agent is being woken for the
end of a step), `closed` and `none` (nobody started an agent on it). `unknown` is also the word of a resting task whose
end the hub cannot prove (`UNPROVEN`, ADR-4681); the reason names which.
Every record of the hub derives the task's state at its write, so the word needs no other input."""
SINCE_KINDS: Mapping[str, str] = MappingProxyType(
    {
        "working": "working",
        "result": "done",
        "question": "needs_decision",
        "merge": "needs_decision",
        "pull": "pull",
        "assigned": "needs_decision",
        "starting": "starting",
        "failed": "blocked",
        "paused": "paused",
        "waits": "waits",
        "unknown": "unknown",
        "closed": "done",
        "none": "none",
    }
)
"""The words of the "since" line of each state (the clients' `attention.since.<kind>`): `done` and `none` name a time,
the others a duration; they follow the state word, never the list the task stands in."""
NEXT_ACTIONS: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        NEEDS_DECISION: MappingProxyType(
            {
                "question": "answer",
                "approval": "approve",
                "connection_missing": "connect",
                "device_missing": "assign",
                "credit_empty": "continue",
                "quota_choice": "consent",
            }
        ),
        BLOCKED: MappingProxyType(
            {
                "model_access_missing": "model",
                # a raised urgency lifts the hold whose threshold the figure then reaches (ADR-1148 section 7 point 5)
                URGENCY_HOLD[1]: "urgency",
                # a new attempt (the newest prompt again, a new main session) can help; the runner makes the
                # replacement of a VM set aside again (HOT-34)
                **dict.fromkeys(
                    ("session_failed", "guest_error", "device_unreachable", "no_capacity", "vm_set_aside"), "retry"
                ),
            }
        ),
    }
)
"""The next step a person may take on a record (ADR-076 section 8): an answer, approve or decline, connect GitHub,
assign a computer, continue after an empty balance, continue with DFX access (ADR-081 section 5), the model settings,
raise the urgency of a task the urgency rule holds (ADR-1148 section 7), "Try again" only where a new attempt can
help; nothing for every other record ("Open task" is always offered).
`blocked/device_failed` offers nothing: the task continues on another device by itself, also one a platform operator
chose a device for (ADR-087 section 3 as rule E-78 point 6 changes it)."""
AUTOMATIC = "automatic"
WAITING_ACTIONS: Mapping[str, str] = MappingProxyType(
    {"no_device": "assign", "placement_full": AUTOMATIC, "placement_offline": AUTOMATIC}
)
"""The next step of a task that waits for a place to run (task state `scheduling`, 06-web.md section 4.4): assign a
device while none is; let the platform choose for a task that still waits with `placement_full` or
`placement_offline` (no longer given since rule E-78, kept for tasks stored with them); nothing for `device_failed`,
and nothing for `device_outdated` (ADR-641 section 2 as amended: the platform already chooses among every device, a
chosen one included, so only an updated device or a cleared model helps)."""


HUB_WORKS, HUB_CONTINUES, HUB_PERSON = "works", "continues", "person"
HUB_MERGES, HUB_WATCHES, HUB_NOTHING, HUB_UNKNOWN = "merges", "watches_pull", "nothing", "unknown"
HUB_NEXT = (HUB_WORKS, HUB_CONTINUES, HUB_PERSON, HUB_MERGES, HUB_WATCHES, HUB_NOTHING, HUB_UNKNOWN)
"""What the hub does next with an open task (ADR-4783, `hub_next`): `works` (an agent works, nothing stands still),
`continues` (the task goes on by itself, at `wait_until` where the record names it; also a resting task whose session
gets a prompt nobody took yet or may still be woken for a result it has not read (`RESULT_UNREAD`), or which the hub is
about to book as finished), `person` (a person has the next step),
`merges` (the hub merges the pull request), `watches_pull` (the hub follows the resting task's open pull request),
`nothing` (the hub starts nothing by itself; a task that rests may still be closed by it once its result counts as
delivered, `agent_hub.tasks.delivered`, which nobody knows before) and `unknown` (nobody knows: the device it depends on
is silent, or its runner does not say whether a test runs, `Inputs.untold`; also a record not derived since the column
exists, for which nothing is stored)."""
UNNAMED_REASONS = frozenset({IDLE, "pull_late_silent", "pull_undecided", "pull_unread"})
"""The reasons that do not say why a task stands still (ADR-4783): with open work such a record is a standstill without
a named reason. The reasons of `working` are not among them: such a task works and stands nowhere (`Inputs.works`), and
every wait has its cause as its reason (ADR-4759). A reason a later release adds counts as named unless it stands
here."""


def agent_state(category: str, reason: str) -> str:
    """The one state word of a record (`AGENT_STATES`); `none` for a category this release does not know."""
    reasons = AGENT_STATES.get(category)
    if reasons is None:
        return "none"
    return reasons.get(reason, reasons[""])


def next_action(category: str, reason: str) -> str | None:
    """The next step of a record (`NEXT_ACTIONS`)."""
    return NEXT_ACTIONS.get(category, {}).get(reason)


def waiting_action(state: str, reason: str | None) -> str | None:
    """The next step of a task that waits for a place to run (`WAITING_ACTIONS`), None for every other task."""
    if state != "scheduling":
        return None
    return WAITING_ACTIONS.get(reason or "")


def waits_for(owner: UUID | str, reason: str, ref_id: UUID | str | None) -> UUID | str | None:
    """The person a record waits for (the list filter `mine`): the person a task captured for another person is
    assigned to (`needs_decision/assigned`, ADR-351), the one a held send needs the confirmation of
    (`needs_decision/confirmation`), else the task's owner."""
    return ref_id if reason in NAMED_PERSON else owner


def served(category: str, reason: str, *, owner: UUID | str, ref_id: UUID | str | None) -> dict[str, Any]:
    """What the clients show of a record (module docstring), in the form of the `attention_row`: the state word and
    its "since" kind, the overview and the situation of an open task, the task state of the design DFX Work, the next
    step and the person it waits for."""
    state = agent_state(category, reason)
    person = waits_for(owner, reason, ref_id)
    return {
        "agent_state": state,
        "since_kind": SINCE_KINDS[state],
        "overview": overview_of(category, reason),
        "situation": situation_of(category, reason),
        "work_state": work_state_of(category, reason),
        "next_action": next_action(category, reason),
        "waits_for": None if person is None else str(person),
    }


def overview_of(category: str, reason: str) -> str | None:
    """The overview of a record (`OVERVIEW`), None for a closed task (and for a category this release does not know)."""
    if category == DONE and reason == CLOSED:
        return None
    for name, categories in OVERVIEW.items():
        if category in categories:
            return name
    return None


def situation_reasons(situation: str) -> tuple[str, list[str], bool]:
    """`(category, reasons, negated)` of a situation for a query: the record's reason is (negated: is not) one of
    `reasons` - for a situation that takes every other reason of its category, the reasons of its siblings."""
    category, reasons = SITUATIONS[situation]
    if reasons is not None:
        return category, list(reasons), False
    taken = [
        reason
        for other, (other_category, other_reasons) in SITUATIONS.items()
        if other != situation and other_category == category and other_reasons is not None
        for reason in other_reasons
    ]
    if category == DONE:
        taken.append(CLOSED)
    return category, taken, True


def situation_of(category: str, reason: str) -> str | None:
    """The situation of a record (`SITUATIONS`), None for a closed task and an unknown category."""
    if category == DONE and reason == CLOSED:
        return None
    fallback = None
    for name, (situation_category, reasons) in SITUATIONS.items():
        if situation_category != category:
            continue
        if reasons is None:
            fallback = name
        elif reason in reasons:
            return name
    return fallback


def work_state_of(category: str, reason: str) -> str | None:
    """The task state of the design DFX Work of a record (`WORK_STATES`), None for a category this release does not
    know: `done` for `done/closed`, `merge` for the situation `merge`, else the state of its overview."""
    if category == DONE and reason == CLOSED:
        return WORK_DONE
    if situation_of(category, reason) == SITUATION_MERGE:
        return WORK_MERGE
    overview = overview_of(category, reason)
    return None if overview is None else WORK_OF_OVERVIEW[overview]


@dataclass(frozen=True)
class Operation:
    """An operation of rule 3: the task's open question, or one of the main session's last turn."""

    id: UUID
    type: str
    state: str
    error_code: str | None
    superseded: bool = False
    """A later operation of the same type of the task succeeded."""


@dataclass(frozen=True)
class Inputs:
    """The metadata the derivation reads (ADR-076 section 2)."""

    task_state: str
    task_reason: str | None
    main_id: UUID | None = None
    main_state: str | None = None
    main_reason: str | None = None
    last_turn: Sequence[Operation] = ()
    """Refused operations of the main session's last turn after the last human input, newest first (rule 3b)."""
    asked: Operation | None = None
    """The task's open question (rule 3a): the newest `human.question` / `human.approval` of a main session of the task
    that succeeded after the last input of a person and was not asked in the turn the main session works in now."""
    device_assigned: bool = True
    operation_running: bool = False
    main_working: bool = False
    subagent_working: bool = False
    main_wait_until: datetime | None = None
    """The main session's wait (ADR-081 section 4)."""
    main_order_waits: bool = False
    """The main session's current access order waits (`hub.session_access.wait`), also an order without an access whose
    wait the hub stores in no `wait_until` (`agent_hub.models.access._written`): the runner holds the session's
    prompts (rule 2a b)."""
    main_dfx_choice: bool = False
    model_consent: bool = False
    """The task's consent to DFX model access (ADR-081 section 5)."""
    credit_exhausted: bool = False
    """The org's credit is exhausted (read only for a main session that waits for model quota or is held)."""
    main_held: bool = False
    """The main session has an open hold of the urgency rule (ADR-1148; read only while its switch is on)."""
    assigned_to: UUID | None = None
    """The person a task with status `todo` is assigned to when that is not its owner (ADR-351), else None."""
    step_of: UUID | None = None
    """The person an open step waits for (ADR-2911): the assignee of a task a `person.request` captured, its owner
    included and whatever its status, or its owner while nobody is assigned; None for every other task."""
    wait_until: datetime | None = None
    """The known end of the wait a `pending` task names (`hub.task.waits`, ADR-4759), else None."""
    confirm_by: UUID | None = None
    """The person whose confirmation a send of the task waits for (rule 2b), else None."""
    confirm_until: datetime | None = None
    """The end of that hold."""
    pull: str | None = None
    """What the open pull request of the task that is furthest from its merge lacks (rule 6, read only for an idle
    task): one of `PULL_LACKS`, `merge` when every one only waits for a person's merge, None without an open one
    (`agent_hub.attention.pulls.lacks_sent`)."""
    conflict_untold: bool = False
    """A link the task watches is in a stored conflict that no session was told of past the bound (ADR-608 amendment
    of 2026-12-12, rule 6, `agent_hub.contexts.watch.tasks_untold`)."""
    pulls_unfinished: bool = False
    """The guard of open pull requests used up its wakes for one of the task's and an agent still has the next step
    (`agent_hub.openpulls.wakes.limited`, `NO_AGENT_STEP`), or
    the task's newest row of the hub's supervision that is not `delivered` is `escalated` under the newest input of
    a person (ADR-1490, rule 6): that about its pull requests or that about its to-dos (ADR-4681)."""
    access_missing_since: datetime | None = None
    """Since when a subagent of the task that has something left to do waits for a model access that does not exist
    (rule 3d, `agent_hub.sessions.derive.unserved_subagents_sql`), else None."""
    retry_until: datetime | None = None
    """When the platform continues a turn of the idle task the model provider refused (rule 3d: the time the runner or
    the hub named, `agent_hub.sessions.derive.retry_until_sql`, else the time the runner's report of it is expected,
    `agent_hub.sessions.work.continuation_expected`), else None."""
    instruction_until: datetime | None = None
    """Until when a suspended subagent waits for a used-up access with an instruction of its parent that waits for it
    (rule 6, the same read), else None."""
    pulls_unheard: datetime | None = None
    """Since when the main session's device takes no notice of the guard of open pull requests while an agent has the
    next step of one of the task's (`agent_hub.openpulls.wakes.silent`, `NO_AGENT_STEP`), else None (rule 6)."""
    ended_early: bool = False
    """The idle task rested `agent_hub.tasks.pending.REST`, and nothing settled the newest early stop of its turns
    (rule 6, ADR-4681)."""
    end_unchecked: bool = False
    """The idle task rested as long since a turn whose end nobody checked (rule 6, ADR-4681)."""
    result_unread: bool = False
    """The idle task rested as long since a turn that left an operation or a subagent at work, whose wake may still come
    (rule 6, ADR-4681)."""
    unsaved: str | None = None
    """What a close of the idle task that rested as long may lose, one of `UNSAVED` (rule 6, ADR-4681 section 8)."""
    wake_undelivered: bool = False
    """The hub gave up waking the main session for the end of a step, nothing proves that it was told, and it began no
    turn since but those of the platform's prompts (ADR-4685, rule 6)."""
    wake_since: datetime | None = None
    """Since when the hub is waking the live main session: the end of the oldest step whose wake its device has not
    confirmed (ADR-4685, rule 6), None while it is not."""
    main_device_away: bool = False
    """The main session's device is offline or retired: what the session does is unknown (KONZEPT E-106)."""
    pull_open: bool = False
    """The task opened a pull request that is neither merged nor closed (`hub_next`); of an idle task not one the hub
    already knows as merged or closed although its link has no outcome yet."""
    silent_since: datetime | None = None
    """Since when a device is offline or retired on which the task's turn, start, operation, test, wake or own wait
    depends: nobody knows whether it goes on (ADR-4783). None while none is."""
    prompt_waits: bool = False
    """The task rests, its main session is live and holds a prompt that no turn took yet: the hub hands it on (rule 6,
    `PROMPT_WAITS`)."""
    closes: bool = False
    """The task rests and nothing keeps it open any more: the hub books it as finished within its next passes
    (`agent_hub.tasks.completion.closes_sql`)."""
    repair_since: datetime | None = None
    """Since when the hub is to start the idle task, which never had a main session, for the repair of an ignored row
    (rule 6), else None: the job `tasks.repair_starts` decides it (`agent_hub.tasks.repair_due.waits`) and stores it."""

    @property
    def works(self) -> bool:
        """Something of the task works now: its state says so, since a wait alone never makes it work (ADR-4759)."""
        return self.task_state == WORKING

    @property
    def untold(self) -> bool:
        """The runner of a test does not say whether it waits or runs, so nobody can tell whether the task works."""
        return self.task_state == UNKNOWN and self.task_reason == TEST_UNREPORTED


@dataclass(frozen=True)
class Attention:
    """A derived record: category, reason, the object the next action refers to, for a wait with a known end, when the
    task continues by itself, and as `need` for an open step what the agent on it waits for (rule 1a), for a failed task
    that the hub's wakes for its pull request are used up (rule 2, `pulls_unfinished`)."""

    category: str
    reason: str
    ref_kind: str | None = None
    ref_id: UUID | None = None
    wait_until: datetime | None = None
    need: str | None = None
    since: datetime | None = None
    """When what the record names began, where the inputs say so (`model_access_missing` of a subagent,
    `REPAIR_PLACE`)."""


def _session(outcome: Outcome, main_id: UUID | None) -> Attention:
    return Attention(*outcome, "session" if main_id is not None else None, main_id)


def _matters(operation: Operation) -> Outcome | None:
    """Rule 3b: the record an operation of the last turn calls for, None when it does not matter."""
    if operation.state in REFUSED_STATES and not operation.superseded and operation.error_code is not None:
        return BLOCKING_CODES.get(operation.error_code)
    return None


def _asked(inputs: Inputs) -> Attention | None:
    """Rule 3a: the task's open question."""
    if inputs.asked is None:
        return None
    return Attention(*QUESTION_TYPES[inputs.asked.type], "operation", inputs.asked.id)


def _last_turn(inputs: Inputs) -> Attention | None:
    """Rule 3b."""
    if inputs.main_state == WORKING:
        return None
    for operation in inputs.last_turn:
        outcome = _matters(operation)
        if outcome is not None:
            return Attention(*outcome, "operation", operation.id)
    return None


def _working(inputs: Inputs) -> Attention:
    if inputs.operation_running:
        return Attention(WORKING, "operation")
    if not inputs.main_working and inputs.subagent_working:
        return Attention(WORKING, "subagents")
    return Attention(WORKING, "working")


def _scheduling(inputs: Inputs) -> Attention:
    known = SCHEDULING_REASONS.get(inputs.task_reason or "")
    # a reason of the workgroup's own devices yields to a missing assignment (the reason may be older than it);
    # the other reasons also cover devices given to the whole organization (KOR-41) and stand as they are
    if known is not None and inputs.task_reason not in WG_DEVICE_REASONS:
        return Attention(*known)
    if not inputs.device_assigned:
        return Attention(NEEDS_DECISION, "device_missing")
    return Attention(*(known or (PENDING, QUEUED)))


def live(main_state: str | None) -> bool:
    """The task has a main session that did not end (rule 2a)."""
    return main_state is not None and main_state not in ENDED


def quota_paused(main_state: str | None, main_reason: str | None) -> bool:
    """The main session is `suspended` with the reason `model_quota_exhausted` - a reason that outlives the wait the
    hub lifted, so it alone says nothing about whether the session still waits (rule 2a b)."""
    return main_state == SUSPENDED and main_reason == MODEL_QUOTA


def waits(
    main_state: str | None, main_reason: str | None, wait_until: datetime | None, order_waits: bool = False
) -> bool:
    """Rule 2a b: the main session is live and waits for model quota (module docstring): its wait time is set, or it
    is suspended for model quota while its current access order still waits (`order_waits`, an order without an access
    whose wait the hub keeps in no `wait_until`). The reason alone is no wait: it outlives the wait the hub lifted."""
    if not live(main_state):
        return False
    return wait_until is not None or (order_waits and quota_paused(main_state, main_reason))


def _held(inputs: Inputs) -> Attention:
    """Rule 2a a (module docstring): credit first, else the hold; no `wait_until`."""
    return _session(CREDIT_EMPTY if inputs.credit_exhausted else URGENCY_HOLD, inputs.main_id)


def _quota(inputs: Inputs) -> Attention:
    """Rule 2a b (module docstring)."""
    if inputs.main_dfx_choice and not inputs.model_consent and not inputs.credit_exhausted:
        return Attention(*QUOTA_CHOICE, "session", inputs.main_id, inputs.main_wait_until)
    return Attention(*QUOTA_WAIT, "session", inputs.main_id, inputs.main_wait_until)


def _held_pulls(inputs: Inputs) -> Outcome | None:
    """Rule 6: what holds the task before the merge of its pull requests - a wake that did not reach it or is on its way
    (ADR-4685), an untold conflict, then an escalation of the hub's supervision (ADR-1490) or used-up wakes of its
    guard, then a device that takes no notice of the guard (ADR-1517 section 10)."""
    if inputs.wake_undelivered:
        return WAKE_UNDELIVERED
    if inputs.wake_since is not None and live(inputs.main_state):
        return WAKE_UNKNOWN if inputs.main_device_away else WAKE_PENDING
    if inputs.conflict_untold:
        return CONFLICT_UNTOLD
    if inputs.pulls_unfinished:
        return PULLS_UNFINISHED
    return None if inputs.pulls_unheard is None else PULLS_UNHEARD


def _idle(inputs: Inputs) -> Attention:
    credit = IDLE_REASONS.get(inputs.main_reason or "")
    if credit is not None:
        return _session(credit, inputs.main_id)
    if inputs.assigned_to is not None and inputs.main_id is None:
        return Attention(*ASSIGNED, "user", inputs.assigned_to)
    held = _held_pulls(inputs)
    # the runner of a silent device may be continuing such a stop: unknown, no wait for a person (KONZEPT E-106)
    unheard = held == PULLS_UNHEARD and inputs.task_reason in CONTINUED_STOPS
    if inputs.task_reason in MODEL_STOP_REASONS and not unheard:
        held = MODEL_REFUSED
    if held is not None:
        return _session(held, inputs.main_id)
    if inputs.pull is not None:
        return Attention(*MERGE) if inputs.pull == MERGE[1] else Attention(DONE, inputs.pull)
    return _unstarted(inputs) if inputs.main_id is None else _after_turn(inputs)


def _unstarted(inputs: Inputs) -> Attention:
    """Rule 6: no main session yet - the hub starts one once a place is free, or nobody started the task."""
    if inputs.repair_since is None:
        return Attention(DONE, UNSTARTED)
    return Attention(*REPAIR_PLACE, since=inputs.repair_since)


def _after_turn(inputs: Inputs) -> Attention:
    """Rule 6: the last turn ended and nothing else holds the task - the next one is on its way (`PROMPT_WAITS`), which
    may still finish what this one left open, or its end is judged."""
    if inputs.prompt_waits:
        return Attention(*PROMPT_WAITS)
    open_end = _open_end(inputs)
    return Attention(DONE, IDLE) if open_end is None else _session(open_end, inputs.main_id)


def _instruction_waits(inputs: Inputs) -> Attention | None:
    """Rule 6: an instruction waits for a subagent whose model quota is used up. What a person must do comes first."""
    if inputs.main_reason in IDLE_REASONS or inputs.task_reason in MODEL_STOP_REASONS:
        return None
    if inputs.instruction_until is None:
        return None
    return Attention(*QUOTA_WAIT, "session", inputs.main_id, inputs.instruction_until)


def _open_end(inputs: Inputs) -> Outcome | None:
    """Rule 6 (ADR-4681): why the end of the last turn of a rested task is none, or what a close of it may lose; None
    when nothing speaks against the end."""
    # an ended session's turn is no longer the question: nobody waits for what it would do next
    if inputs.end_unchecked and live(inputs.main_state):
        return END_UNCHECKED  # before an earlier early stop: nobody knows whether this turn finished its work
    if inputs.ended_early:
        return ENDED_EARLY
    if inputs.result_unread and live(inputs.main_state):
        return RESULT_UNREAD
    # its files stay on the device after it ended as well
    return None if inputs.unsaved is None else (BLOCKED, inputs.unsaved)


def _by_state(inputs: Inputs) -> Attention:
    """Rules 3c and 4-6."""
    match inputs.task_state:
        case "scheduling":
            return _scheduling(inputs)
        case "starting":
            return Attention(PENDING, STARTING)
        case "working":
            return _working(inputs)
        case "pending":
            # a state always carries its cause; one a later hub knows is still a wait
            cause = inputs.task_reason if inputs.task_reason in GOES_ON else "operation"
            # the order of a subagent without an access keeps its time in the order alone (`Inputs.instruction_until`)
            ordered = inputs.instruction_until if cause == QUOTA_WAIT[1] else None
            return Attention(PENDING, cause, wait_until=inputs.wait_until or ordered)
        case "unknown":
            return Attention(UNKNOWN, inputs.task_reason if inputs.task_reason in UNKNOWNS else DEVICE_SILENT)
        case _:
            return _continues(inputs) or _instruction_waits(inputs) or _idle(inputs)


def _continues(inputs: Inputs) -> Attention | None:
    """Rule 3d: a task that stands still goes on by itself at a time, or no time is known because a subagent has no
    model access. The task is `pending` meanwhile; the inputs name it `idle` with the class of its stop, as it is once
    nothing continues it (`agent_hub.attention.store`)."""
    if inputs.task_state != "idle":
        return None
    if inputs.access_missing_since is not None:
        return Attention(*ACCESS_MISSING, "session", inputs.main_id, since=inputs.access_missing_since)
    if inputs.retry_until is not None:
        return Attention(*MODEL_RETRY, wait_until=inputs.retry_until)
    return None


def _ended(inputs: Inputs) -> Attention | None:
    """Rules 2 and 2a: the task failed (beside its reason `need` says that the hub's wakes for its pull request are used
    up, so no further session starts by itself), or its main session waits for model quota."""
    if inputs.task_state == "failed":
        reason = inputs.main_reason or inputs.task_reason or ""
        failed = _session(FAILED_REASONS.get(reason, FAILED_DEFAULT), inputs.main_id)
        # a failure that waits for a person's decision names that decision alone
        tells = inputs.pulls_unfinished and failed.category == BLOCKED
        return replace(failed, need=PULLS_UNFINISHED[1]) if tells else failed
    found = None
    if inputs.main_held and live(inputs.main_state):
        found = _held(inputs)
    elif waits(inputs.main_state, inputs.main_reason, inputs.main_wait_until, inputs.main_order_waits):
        found = _quota(inputs)
    if found is not None:
        # another part of the task works, is unknown or waits for a person: the wait stands beside it in
        # `hub.task.waits` (ADR-4759)
        beside = inputs.task_state in (WORKING, UNKNOWN) or inputs.confirm_by is not None
        return None if beside and found.category == BLOCKED else found
    if inputs.credit_exhausted and quota_paused(inputs.main_state, inputs.main_reason):
        # credit first (ADR-081 section 4 point 6): the quota wait is lifted, but the runner keeps the session
        # suspended while the organization's credit is used up
        return _session(CREDIT_EMPTY, inputs.main_id)
    return None


def _confirmation(inputs: Inputs) -> Attention | None:
    """Rule 2b."""
    if inputs.confirm_by is None:
        return None
    return Attention(*CONFIRMATION_ASKED, "user", inputs.confirm_by, inputs.confirm_until)


def derive(inputs: Inputs) -> Attention:
    """The attention record of a task (module docstring)."""
    if inputs.task_state == "closed":
        return Attention(DONE, CLOSED)
    rest = _ended(inputs) or _confirmation(inputs) or _last_turn(inputs) or _by_state(inputs)
    needed = rest.category == NEEDS_DECISION and rest.reason in BEFORE_ANSWER
    if inputs.step_of is not None:
        return Attention(*ASSIGNED, "user", inputs.step_of, need=rest.reason if needed else None)
    asked = _asked(inputs)
    # a held send waits for minutes and for a person who may be another one than the question's (rule 2b)
    held = (rest.category, rest.reason) == CONFIRMATION_ASKED
    if asked is None or needed or held:
        return rest
    return asked


def hub_next(inputs: Inputs, record: Attention) -> str | None:
    """What the hub does next with the task of the derived `record` (`HUB_NEXT`), None for a closed task. It follows
    the facts, the category and the state word, and names a reason only where these do not tell, so a reason a later
    release adds has a next step too."""
    word = agent_state(record.category, record.reason)
    if word == "closed":
        return None
    # its device or the runner of its test says nothing, or the device of its agent takes no notice: nobody knows
    if record.category == UNKNOWN or (record.category, record.reason) == PULLS_UNHEARD:
        return HUB_UNKNOWN
    # the task that waits for model quota goes on by itself, also while its owner may choose DFX access before that
    if record.category == NEEDS_DECISION and record.reason != QUOTA_CHOICE[1]:
        return HUB_PERSON
    if record.category == WORKING:
        return HUB_WORKS
    # the wake for an unread result may still come, and its bound ends the record (`agent_hub.tasks.pending.WAKE_BOUND`)
    unread = (record.category, record.reason) == RESULT_UNREAD
    waiting = record.wait_until is not None or word == "paused" or unread
    placed_later = inputs.task_state in ("scheduling", "starting")  # the scheduler tries again by itself
    # the hub hands a waiting prompt to the session of a stuck task, or of one whose end is not proven, as to any other
    handed_on = record.category == BLOCKED and inputs.prompt_waits
    if record.category not in (BLOCKED, DONE) or waiting or placed_later or handed_on:
        # what it waits for depends on a device: of a silent one nobody knows whether it goes on
        return HUB_CONTINUES if inputs.silent_since is None else HUB_UNKNOWN
    # a blocked one is stuck, or its end is not proven (`UNPROVEN`): whether a guard of its pull request wakes it
    # depends on the repository
    return HUB_PERSON if record.category == BLOCKED else _at_rest(inputs, record)


NEXT_OF_PULL: Mapping[str, str] = MappingProxyType({"pull_hub_merge": HUB_MERGES, "pull_person": HUB_PERSON})
"""The next step of a resting task whose pull request already names who has it: the hub's merge, or a named person."""
_BY_ITSELF = (HUB_CONTINUES, HUB_UNKNOWN)
NEXT_STEPS: Mapping[str, Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        NEEDS_DECISION: MappingProxyType({QUOTA_CHOICE[1]: _BY_ITSELF, "": (HUB_PERSON,)}),
        BLOCKED: MappingProxyType(
            {
                **dict.fromkeys((*PAUSED_REASONS, RESULT_UNREAD[1]), _BY_ITSELF),
                PULLS_UNHEARD[1]: (HUB_UNKNOWN,),
                "": (HUB_PERSON, *_BY_ITSELF),
            }
        ),
        WORKING: MappingProxyType({"": (HUB_WORKS,)}),
        PENDING: MappingProxyType({"": _BY_ITSELF}),
        UNKNOWN: MappingProxyType({"": (HUB_UNKNOWN,)}),
        DONE: MappingProxyType(
            {
                **{reason: (step,) for reason, step in NEXT_OF_PULL.items()},
                **dict.fromkeys((IDLE, UNSTARTED), (HUB_NOTHING, *_BY_ITSELF)),
                "": (HUB_WATCHES, HUB_NOTHING, *_BY_ITSELF),
            }
        ),
    }
)
"""The next steps `hub_next` can give an open record: category → reason → steps, `""` every other reason of the category
(a test compares them with the derivation). A stored record with another one was written by a hub that does not know the
column (`agent_hub.attention.standstill`)."""


def _at_rest(inputs: Inputs, record: Attention) -> str:
    """`hub_next` of a `done` record: the task rests and waits for nothing."""
    named = NEXT_OF_PULL.get(record.reason)
    if named is not None:
        return named
    if inputs.silent_since is not None:  # an operation, a prompt or a wake of it depends on a device nobody hears
        return HUB_UNKNOWN
    if inputs.prompt_waits or inputs.closes:
        return HUB_CONTINUES
    return HUB_WATCHES if inputs.pull_open else HUB_NOTHING
