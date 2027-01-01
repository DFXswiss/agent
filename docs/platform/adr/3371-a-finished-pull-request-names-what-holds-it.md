# ADR-3371: A finished pull request names what holds it and never rests

Status: Accepted (2026-12-27), on the owner's order of that day that no open pull request may rest.
It amends [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md): its addendum "The hub leads every pull request" (the reasons of a wait in the step `done`).

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: Once a head is finished the coordinator reads what keeps the hub from Ready or the merge.
  A session gets a job for what it can remove, a person's step has a reason of its own, and the hub has one hour for its own step.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The hub itself makes a finished pull request Ready and merges it ([ADR-695](695-auto-merge-per-task-and-pull-request.md), [ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md)).
  It decides both every few seconds.
- The coordinator's last step `done` only waited for that, with the reason `ready_pending` or `merge_pending` and without an end.
- So a pull request rested there whatever held it:
  - Its text broke a rule, or a reviewer requested changes: a session can remove that, but got no job.
  - Its author is no admin, or a person switched its merge off: nobody saw that only a person can go on.
  - The hub had tried Ready or the merge three times and stopped (`agent_hub.prflow.ready`, `agent_hub.merging.executor`).

## Decision

1. **One read says what holds it.**
   `agent_hub.coordinator.finish` asks the functions auto-merge decides with (`agent_hub.automerge.conditions.holding`) on the facts the hub keeps, with the conditions a person set on the links of the pull request, so both say the same.
   It runs in the job `coordinator.sweep` for a head whose checks are green, reads only the hub's own rows and asks GitHub nothing.
2. **What a session can remove is a job at once.**
   These are the title or text (`pr_text`), a missing summary block (`summary_missing`), the migrations (`migrations`) and requested changes (`changes_requested`).
   The job is `ask` with that reason, and its text names the one step that is left.
   It comes also when a person has to merge afterwards: everything before that step is finished first.
   It ends without a new head as soon as the hold is gone, and a job no session got yet is withdrawn then.
   Amended by #4711: so is a link whose merge the hub stopped after refusals of exactly this head (`merge_stopped`), while no other link is left that auto-merge would take.
   The job names the reason of the last merge request, and a new head starts the link again ([ADR-695](695-auto-merge-per-task-and-pull-request.md) section 10 point 6).
   When a person cancelled the last request of the head, also a first one that stopped no link or one the orchestration handed over, the wait is that person's (`person_merge`); the hub's own cancel is none, since it orders the merge again.
3. **Requested changes are ordered once per request**, also over a new head, and again at most twice (`REOFFERS`) when nobody works on them.
   Only the reviewer can take the request back, so after that the wait is a person's.
   A request is the review that asks, by GitHub's ID: a second reviewer's gets its own job while the first one still stands.
   A job ends when none of the requests it came for stands any more, also while another one still holds the merge.
   A request counts as ordered from the moment a session got its job, until the hub reads that it was taken back, also while the session's turn runs.
   A state from before the IDs knows of one ordered request only, so the oldest one that stands counts as that one and every other gets its job.
4. **A person's step has its own reason, `person_merge`.**
   It stands for exactly these:
   - No admin's session created the pull request, and no merge order covers it.
   - It comes from a fork or goes into a release branch or another base the hub does not merge into.
   - It changes a path the merge rules protect.
   - A person set it back to draft, or switched the merge of it off.
   - It lacks an approval that a link or the workgroup asks for, or a merge method the hub may use, or the head is in no class that merges by itself.
   - A check that a link names did not pass or never came.
   - The workgroup has no merge account, or the hub hands no merge to its executor.
   - The merges of the organization are frozen, the executor cannot pass the merge constraints of the workgroup, or it cannot write for the organization.
     These three count for a pull request that is out of draft; the hub still makes a draft Ready.

   Since 2026-12-31 it also stands in the step `checks` for the head of a fork of which at least one required light workflow still has no run after 15 minutes ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "A branch in a fork gets no light checks from the hub").
5. **An earlier pull request of the line `Merge order` that is still open** is the wait `earlier_open`.
   The hub reads its state in every pass and goes on when it is merged or closed.
   Amended by #4711: pull requests that name each other, or a longer ring, would wait for ever.
   The hub finds the ring in its stored facts, and the newest pull request of it that the hub leads gets the job `ask` with the reason `merge_order_ring` to correct its text; the others go on waiting.
   It reads the ring in pages of 200 pull requests until it has all of them, since a ring read in part names nobody.
   Each page also starts at no more than 200 of them, so the lists it sends stay as short as those it gets.
   It gets that job also when a person holds its merge or a reviewer requested changes, since the others wait for its text.
   One that may never reach `done`, where the job comes, is passed over while another one can take it: a head without a change, and a fork's, whose light checks the hub does not start.
   No merge passes the hold meanwhile: which one comes first is for the texts to say.
   Since 2026-12-29 a head that adds nothing to its base is the wait `no_change_yet`, which ends with a new head.
6. **The hub has one hour (`HUB_WAIT`) when nothing holds it.**
   The hour counts from the finish or from the end of the newest check run, whichever is later, and not while a check runs.
   It also starts only after the quiet time of a link: a new head would start that time again, so no job comes for it.
   Then the session gets the job `ask` with the reason `not_merged`: it finds what the hub does not see, or brings a new head, for which the hub's three attempts start again.
   Like every job `ask` it comes again without an end ([ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md)).
   Amended by #4711: a merge request of the head that waits or runs holds the hour as a check run does, and its end starts the hour again, both at most `CHECKS_WAIT` after the finish; the job names its reason and whether it ended.
   A merge request that starts within that time takes back a job no session got yet, whose new head would end the merge; the time goes on from the finish and does not start again.
   So does one that started and ended before the hub looked again, while the hour from its end is not over.
   A job stored before the hub kept the start of that time counts from an hour before the job, because that hour was over by then: a merge request takes it back for up to five hours after it was ordered.
   Only the time in which the hub's facts of the head were fresh counts, whether the finish, a check run or a merge request started the hour: while they are only stale, as after a push to the base, the head stays in `done` with their read reason.
   The same holds while the job `not_merged` is out: stale time since then uses up nothing of the time in which a merge request takes it back.
   Of several stale times each moves an end by the part that lies after it, and by nothing before it.
   Facts that stay stale for `CHECKS_WAIT` end in the job `ask` with the reason `checks`.
7. **A finished head whose reviews are records gets the closing job only where Ready is left to its session** (#4711).
   Elsewhere the hub keeps the closing record and makes the pull request Ready itself, so the job would be a turn of the session without work.
   The step goes to `done` at once, and the record is written in the same transaction.
   The hub's own Ready asks for more than the session's: it leaves a draft alone that only a person merges (point 4) or whose reviewer requested changes, while the session's needs the reviews of the head alone ([ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md)).
   Such a draft gets the job once per head, also when that hold comes only after the finish.
   With requested changes it comes once a session got the job of each request that stands (point 3).
   Ready stays apart from the merge, which keeps every condition.
   No job comes while the session's Ready would be refused as well: the pull request waits for a person or an earlier one, or its draft is held by more than one account.
   A draft one account alone set back gets the job, since that may be the session's own; the platform decides at its Ready.

A build of facts that lacks a field of the decision names no hold, and nothing is ordered on it.
Migrations without a judgement - no status, a pending one or one the hub could not read - are no hold either.
Nor are reviews the hub could not read a request for changes; the merge itself still waits until it read them.
Both points about requested changes were amended on 2026-12-28 after Review 2 of #3371, of #3652 and of #3673.
There is no feature switch of its own: the rule holds while the hub leads a pull request.

## Consequences

- The page of a pull request shows `person_merge` as open and `earlier_open` as running (`agent_hub.mergepolicy.tree`).
- The state of a pull request has five values more (`hub_since`, `stale_since`, `stale_spans`, `ready_open`, `changes` in the JSON of `hub.task_mode.driver_state`), written only when they are set.
- Its job names the requests it came for (`requests`), the reason of the last merge request (`code`), whether that one goes on (`merging`) and since when the hub's own step was due (`hub_since`), and the kept facts of a build name those that stand (`changes_by`) or that they were not read (`changes_unread`).
- The audit field `reason` of `task.mode_driver` takes the two new waits; no table, column or route changes.
- Each pass costs three statements more per finished pull request, a fourth where a link names checks, and one for its merge requests where nothing holds it, or for a ring where it waits for an earlier pull request (one more per further 200 it leads to), all by their keys.

## Alternatives considered

- **A longer list of waits without a job**: it would name the hold, but the pull request would still rest.
- **An open step for the person**: the owner's order rules it out, the pull request itself shows what is left.
- **Let the coordinator make the pull request Ready or merge it**: a second place would decide the merge.
- **A job for every hold, also a person's**: no session can end it, so its job would come again for ever.
