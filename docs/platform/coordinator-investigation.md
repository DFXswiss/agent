# The coordinator from publishing to the merge: steps, waits, ends and gaps

This document records how the hub leads a pull request in the working mode `coordinator`, and what is missing before the mode may be trusted with many tasks.
It describes the code at commit `ba570115284a3e20be520205b47ea32fc3683bcb` (2026-12-31).
It was made by reading the code and its tests; no load was measured for it.
A figure marked as an estimate is no measurement.
The decisions behind the mode are in [ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md) and the records it names.
Paths without a directory are below `src/agent_hub/coordinator/`.
The times hold while the hub leads the pull request (`Facts.leads`); a task that a person put into the mode alone repeats fewer jobs.

## Result

- The state machine is sound: jobs of several pull requests go out side by side, locks prevent a doubled decision, and no path was found that sends a write to GitHub twice.
- No livelock was found while the base keeps moving, and no security defect.
- The mode is not ready to be switched on: ten gaps have to be closed first, listed below as G1 to G10.
  All ten are closed on `develop` since; the section "Gaps" names the pull requests.
- Most of these gaps have one pattern: a step gives up or repeats without an end, and nobody is told.

## How one pull request is led

1. A push, a review record, a check result, the end of a merge request or the end of a turn changes the facts the hub keeps.
2. The job `coordinator.step` decides the pull request's task after the hub rebuilt its facts or a merge request of it ended, and the job `coordinator.sweep` decides the tasks again, at most 500 in a pass, 60 seconds after its last pass ended.
   The waits `coordinator.step` adds itself stay below one second; its pass decides the noted tasks one after another, so with many noted at once the later ones wait for those before them too.
   With more than 500 tasks each pass of `coordinator.sweep` goes on after the last task of the pass before, and a new process starts at the first one.
3. One transaction per task holds the row of its mode, reads the facts of every pull request and asks the pure machine (`machine.py`) for the next step.
4. A job is stored as an order and offered to the device of the main session, which hands it over as a prompt.
5. The session does the work or starts a subagent for it, and the result comes back as a record or a new head, never as text the hub interprets.
6. The hub alone starts the light checks, takes the pull request out of draft and merges it.

Every new step, job and wait reason writes the audit action `task.mode_driver` and shows on the page of the task and of the pull request.
The list below names only what differs from that.

## Steps

One entry per step: what starts it, what ends it, its longest time, and what follows when the time is over.

- **start**
  - Starts: the hub keeps no facts of the pull request yet.
  - Ends: the facts are read.
  - Longest time: 17 minutes, then the job `hand_back`; at once when the hub can never lead this pull request.
- **observe**
  - Starts: a new or reopened head.
  - Ends: the first job.
  - Longest time: 1 hour while the author works on (`AUTHOR_WAIT`), for the main session's own turn 10 minutes after its last write of a head (`OWN_TURN_WAIT`).
    10 minutes for an unread change or a carried review, 15 minutes for an unknown merge state, 2 hours while an automatic conflict repair is outstanding.
  - On failure: Review 1 is ordered.
    After an unknown merge state the job `conflict` comes instead when GitHub's last answer was a conflict or an automatic repair is outstanding.
    A head without any change waits without a limit, watched by the hourly guard of open pull requests.
- **review_1** and **review_2**
  - Starts: the head is finished, or for Review 2 Review 1 is clean and the light checks and rows are green.
  - Ends: a review record, or a new head.
  - Longest time: 4 hours per try (`REVIEW_WAIT`), 15 minutes once nothing works on it any more, two tries.
  - On failure: the job `ask` with the reason `no_verdict`.
- **fixing**
  - Starts: a review with defects, a red check, or missing rows of the heavy runs.
  - Ends: a new head.
  - Longest time: none in total; the job comes again after 15, 30, 60 and 120 quiet minutes, at the latest 6 hours after its delivery.
- **conflict**
  - Starts: GitHub reports a conflict with the base.
  - Ends: a new head.
  - Longest time: as `fixing`; an order of the automatic conflict repair that came first gets 2 hours, 6 while work runs.
- **checks**
  - Starts: the light checks before Review 2, all checks after it.
  - Ends: green or red.
  - Longest time: 6 hours per head (`CHECKS_WAIT`), 15 minutes where nothing makes the checks green by itself (`LIGHT_WAIT`).
    For held checks the 15 minutes count from the moment the head began to wait for them (`State.stuck_since`).
    For missing light checks they count from the later of that moment and the hub's newest start or recovery of them (`Facts.light_tried`), within the 6 hours of the head (`machine._checks_end`).
    So a recovery at minute 10 moves the end to minute 25; when the recovery brought no run either, the job comes at once.
    The 15 minutes hold for missing light checks only where the hub owes a start of them (`machine._stuck`, `Facts.light_absent`); else the head waits its 6 hours from the begin of the wait.
    Where GitHub's own workflows are the light checks, a draft a person holds since its Review 1 is such a head, because the hub starts none for it (`store.light_absent`).
    A fork's head whose light checks have no run waits 15 minutes; once they have one, its 6 hours begin.
  - On failure: the job `ask` with the reason `checks`; for the fork's head without a run the wait for a person (`person_merge`).
- **rerun**
  - Starts: a red run that a session may start again; never in `DFXswiss/agent` and `DFXswiss/backend`.
  - Ends: a new attempt.
  - Longest time: 15 minutes, then the job `fix_checks`.
- **closing**
  - Starts: both reviews are clean and every check is green.
    Since #4711, while the hub leads and its closing record alone counts, only for a draft whose Ready is left to its session.
  - Ends: the pass after the delivery of the job.
  - Longest time: none while undelivered; it does not hold the hub's own Ready and merge.
- **done**
  - Starts: both reviews are clean and every check is green, or the closing job was delivered where one is due.
  - Ends: the merge.
  - Longest time: 1 hour after the last check or merge request (`HUB_WAIT`), then the job `ask` with the reason `not_merged`; no limit while a person, a freeze or an earlier pull request holds it.
    The hour starts only after the quiet time of a link, and time with stale facts is none of it.
- **asked**
  - Starts: a limit of another step is over, or at once for a cause only the session can clear.
    These causes are the text of the pull request (`pr_text`), a missing summary (`summary_missing`), a migration (`migrations`) and requested changes (`changes_requested`).
    Since #4711 they are also a stopped merge (`merge_stopped`) and a ring of the line `Merge order` (`merge_order_ring`).
  - Ends: a new head, or the cause is gone.
  - Longest time: none; the job comes again after 15, 30, 60 and 120 minutes, and then every 2 hours.
- **handed_back**
  - Starts: the hub cannot lead this pull request, for example because its repository is outside the core list.
  - Ends: the hub can lead it again, or the pull request ends.
  - Longest time: none; the job is repeated in the same rhythm, for a pull request the hub does not watch it comes once.
  - On failure: the hourly guard watches an open pull request of a core repository.
- **closed**
  - Starts: the pull request is merged or closed.
  - Ends: it is reopened.

## Jobs

Delivery is the same for every job.
A job the session does not take is told again after 15, 45 and 105 minutes and then every 2 hours, and the audit names it `undelivered` once.
A resting session is replaced after 1 hour when it was able to take the job for 15 minutes without a break; an ended session gets a new start after 10 minutes, and then after 30, 60 and 120.

| Job | Starts | Ends | Limit after delivery | Then |
|---|---|---|---|---|
| `review_1`, `review_2` | head finished, or light checks green | review record | 4 h per try | second try, then `ask` |
| `fix_review` | review with defects | new head | none in total | offered again |
| `fix_checks` | red check, open or refused rows | new head | none in total | offered again |
| `rerun` | red run that may start again | new attempt | 15 min | `fix_checks` |
| `conflict` | conflict with the base | new head | none in total | offered again |
| `closing` | everything clean and green, with the condition of the step `closing` | its delivery | none | nothing |
| `ask` | a limit is over, or at once for a cause only the session can clear (step `asked`) | new head, or the cause is gone | none | offered again |
| `hand_back` | the hub cannot lead it | the hub can again | none | offered again |
| `write_back`, unused while records decide | the hub could not write the label `ci`, the closing comment or a review comment | once | none | nothing |

A write the hub claimed and never finished is ended after 10 minutes (`CLAIM_WAIT`).
That bounds the hub's write before the job `write_back`, not the job after its delivery.
A comment whose outcome is unclear is never given back, since it may be on GitHub already.

## Named waits

| Reason | Longest time | Then |
|---|---|---|
| `checks_pending` | 6 h | `ask` |
| `checks_held` | 15 min where nothing makes them green by itself, else 6 h | `ask` |
| `light_missing` | 15 min where the hub owes a start, counted anew from its newest one, 6 h at most; else 6 h | `ask` |
| `read_failed`, `read_throttled`, `not_read_yet` | 6 h while the checks are unread | `ask` |
| `rerun_pending` | 15 min | `fix_checks` |
| `auto_fix` | 2 h, 6 h with work | `ask` |
| `turn_open` | without a Review 1 10 min after the last write, 1 h at most; else 2 h of silence, device connected for 15 min | Review 1, else the next step |
| `merge_unknown` | 15 min, 2 h with an automatic repair | `conflict` after a conflicting last answer or with an automatic repair outstanding, else the review |
| `change_unread`, `carry_pending` | 10 min | Review 1 |
| `review_running` | 4 h | second try |
| `review2_unread` | 2 h | goes on |
| `work_running` | 1 h for the author, 6 h after a fix | the job |
| `fix_running`, `person_asked` | 6 h per repeat, none in total | the same job |
| `ready_pending`, `merge_pending` | 1 h, which starts only after the quiet time of a link | `ask` |
| `person_wait`, `person_merge`, `earlier_open` | none, by design | nothing |
| `fork_head` | 15 min | `person_merge`, without a job |
| `no_change_yet`, `other_job` | none | nothing |
| `silent` | none, an error in the log after 2 min | an alert once the count stays above 0 for 5 min |

## How long it takes

These are estimates from the constants; the time of a review and of a check is not in them.

- From publishing to the start of Review 1: 1 to 2 minutes when all goes well.
- One disturbance adds up to 1 hour (the author's turn stays open, or a session does not take its job) or up to 4 hours (a review hangs).
- From the last fix to the merge the hub itself adds 5 to 10 minutes when all goes well.
- One disturbance adds up to 6 hours (the light checks never start), up to 8 (a review hangs twice), or has no end (a turn hangs).
- Two of these are shorter since: the main session's own turn holds a head for 10 minutes after its last write (G11), and light checks without a run give a job after 15 minutes (G1).
  Those 15 minutes count anew from the hub's newest start of the light checks, so a recovery moves them (step `checks`).
- A turn that hangs has an end since: after 2 hours without a sign of work it holds nothing any more (G4, `store.hung`).
  Its device must also have been connected for 15 minutes without a break (`store._NO_SIGN`), so a recent reconnect delays that end although no work was done.

## The known causes of the standstill of 2026-12-27

Where a row of the two tables names G3, G7, G9, G11 or G14 as open, the gap is closed since ("Closed since this investigation" below).

| Cause | Today | Proof |
|---|---|---|
| Review 1 waited for work on another pull request | gone, for a repeat too since ADR-4700 (G4) | `test_parallel.py`, `test_leads.py` |
| Every head waited up to 2 hours | gone; the author's own turn still holds 1 hour (G11) | `test_parallel.py`, `test_leads_machine.py` |
| One job at a time per task | gone, proven for two pull requests | `test_parallel.py` |
| The session may not help itself | it may since #4702 (G12): 15 minutes after a review fell due without a job | `test_own_way.py` |

The repairs that followed:

| Repair | Today | Proof |
|---|---|---|
| A job left behind comes again | works | `test_leads.py`, `test_parallel.py` |
| A job nobody takes is told again and the session replaced | works; G4 is repaired by ADR-4700 | `test_untaken.py`, `test_hung.py` |
| A finished pull request names what holds it | works, except G3 | `test_finish.py`, `test_finished.py` |
| `hand_back` ends | works | `test_hand_back_ends.py` |
| Pull requests of one task move in parallel | works; G4 is repaired by ADR-4700 | `test_parallel.py` |
| The step follows the event at once | works, but costs load (G9) | `test_coordinator.py` |
| A lost delivery hands no job out twice | works, except after a restart of the runner (G14) | `test_lost_delivery.py` |
| The setting of the workgroup switches tasks on | works; switching off does not (G7) | `test_hub_leads.py` |
| The hub starts light checks a controller owes | works for the platform's own CI | `cistart/test_owed.py` |

All these tests are below `tests/platform/hub/coordinator/`, except `cistart/test_owed.py` in `tests/platform/hub/` and `test_lost_delivery.py` in `tests/platform/runner/notices/`.
Except for `test_leads_machine.py`, most of `test_finish.py` and several tests of `test_own_way.py`, which test the pure machine, the hub's tests run the real step on PostgreSQL.

## Disturbances

- **Many pull requests and tasks**: a pass takes up to 500 tasks one after another, and enrolment takes 20 tasks per pass, so 100 tasks are led after about 5 minutes.
- **Reviews in parallel**: every review is a subagent of its own; the main session requests them all in one turn and is the only serial point.
- **A crashed or lost session**: it counts as gone after 10 minutes, and its delivered jobs are offered again at most twice.
- **A session that hangs in its turn**: it is replaced after two hours without a sign of work (G4, repaired by ADR-4700).
  This too needs the 15 minutes of unbroken connection of its device.
- **An expired token**: it is renewed 5 minutes before its end; a revoked one costs one attempt of a start or a Ready (G1).
- **A restart of the hub in the middle of a step**: the transaction rolls back and the next pass repeats it.
- **A restart between a claim and its call to GitHub**: a merge is read back and tried again within minutes, a start of the light checks is lost (G1).
- **GitHub unreachable or rate limited**: reads wait and catch up in about a minute after its end; writes can be given up for good (G1, G2).
- **A lost, doubled or late webhook**: found by the ledger of deliveries within 60 seconds, dropped by its ID, or ignored by its age.
- **A base that keeps moving**: a clean merge of the base keeps both reviews and asks for new light checks only where the hub's record carries them over; else the head is reviewed again.
  - The mode's own carry-over judgements count only while the review comments decide: then a carried Review 1 is dropped when the light checks have no run after 15 minutes, and a private repository carries nothing.
  - Every push to the base makes the facts of all its pull requests stale (G9).
- **A conflict between two pull requests of one task**: each is compared with the base alone, so the second one conflicts once more after the first is merged.
- **Repeated findings**: from 10 rounds on the pull request is shown and each next Review 1 waits longer (G5, repaired by ADR-4718).
- **A red check the pull request did not cause**: in `DFXswiss/agent` the hub starts the light run once more only when a time limit or a proven failure of a runner or of GitHub ended every red check of the head (G1); elsewhere one new run first.
  - One check that is red because of the code prevents that start; the hub's own verdicts, the rows of the heavy runs and helper jobs do not count.
  - For `DFXswiss/backend` the hub plans no second start and refuses one: its CI controller repeats a check that an infrastructure error ended ([ADR-1467](adr/1467-coordinator-triage-of-red-checks.md) section 2).
- **A repository outside the core list**: never led; a task already in the mode gets the job `hand_back`.
- **A person who intervenes**: a push starts a new head, a close or merge ends the state, a hold stops only Ready and merge, and their prompt goes before every job.
- **A second hub process**: the schedule has no lock between processes, but every claim has one, so no doubled write was found.

## Compared with the way without the coordinator

Both ways share the start of the light checks, the reading of reviews, the conditions of a merge, Ready and the merge itself.

| Step | With the coordinator | Why |
|---|---|---|
| Start of Review 1 | slower by 1 to 2 min | the session starts it in the same turn otherwise |
| Repair of findings | slower per round | each round needs a new job |
| Red light check | faster when the session rests | the job comes within a minute |
| Review 2 | later, but fewer are wasted | it waits for green light checks |
| Conflict | the same speed | one of two mechanisms stands back |
| Ready | one needless turn, gone since #4711 | the hub does it itself (G16) |
| Finished but not merged | faster, with a reason | the hourly guard otherwise |
| A resting or ended session | better | told again and replaced |
| A turn that stopped early | missing, continued since #4702 | not continued once a job was delivered (G13) |

A clean pull request costs about three more prompts of the main session than without the coordinator.
The mode wins when a session rests, ends or forgets, and loses while a session is alive and attentive.

## Load

The trial of 2026-12-26 and 2026-12-27 was stopped because the platform became slow.
The audit of one workgroup shows what changed; it is a correlation and proves no cause.

| Average per day | 21 to 23 Dec | 25 to 27 Dec, led | 29 to 30 Dec |
|---|---|---|---|
| Waits for the budget of GitHub | 2,736 | 10,585 | 25 |
| Decisions of the coordinator | 215 | 18,824 | 0 |
| Turns of sessions | 10,247 | 12,701 | 7,190 |
| Operations | 34,216 | 59,572 | 45,355 |

- Two passes of the sweep measured from the audit took 8 to 10 seconds, so a pass that overruns its minute is unlikely to be the main cause.
- The likely causes are the exhausted budget of GitHub, more turns of sessions, and a step that runs inside the few workers that build the facts.
- The waits for GitHub were already high on 23 December, before the trial.

## Gaps

### Closed since this investigation

The table names the gaps whose repair is merged into `develop`, as of 2027-01-02; a gap it does not name is not closed there.
The column of the follow-ups is a selection; later pull requests may have changed the same code.
The other sections describe the state at the commit named at the top unless a sentence names a later repair.

| Gap | Repaired by | Follow-ups |
|---|---|---|
| G1 | #4696 | #4770, #4823, #4824, #4835, #4863 |
| G2 | #4697 | #4748, #4825, #4903 |
| G3 | #4711 | #4844 |
| G4, G5, G15, G17, G18, G20, G22, G23, G24 | #4700 | #4816, #4926, #5154, #5249, #5324, #5358 |
| G6 | #4714 | none merged |
| G7, G8, G26 | #4701 | #4886, #5597 |
| G9 | #4693 | #4770, #4822 |
| G10 | #4695 | #4785, #4861, #4879 |
| G11, G12, G13 | #4702 | #4854, #4871 |
| G14 | #4699 | #4745 |
| G16 | #4711 | none merged |
| G19 | #4711 | #4844 |
| G21 | #4703 | #4833 |
| G25 | #4742 | #4758 |
| G27 | #4737 | #4820, #4971 |

- #4700 also brought the work of #4698 and #4718 into `develop`, so neither of these two was merged by itself.
- G3: the step `done` names a stopped, queued or running merge, and time with stale facts is none of the hub's hour ([ADR-3371](adr/3371-a-finished-pull-request-names-what-holds-it.md) points 2 and 6).
- G14: the runner keeps the list of a prompt's jobs before the guest gets it, so a restart hands none a second time ([ADR-3486](adr/3486-every-pull-request-of-a-task-is-driven-in-parallel.md)); a prompt the guest lost is handed again after 15 minutes of rest.
  Its limits - a link to the guest that was down, an older runner, a registration whose answer was lost - are named there.
- G16: while the hub leads and its closing record alone counts, the job `closing` comes only for a draft whose Ready is left to its session (ADR-3371 point 7).
- G19: the newest pull request of the ring that the hub leads gets the job to correct its text (ADR-3371 point 5).
- G21: while the review records decide, one rule alone carries a review of an unchanged change, the record of [ADR-2930](adr/2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md); approved screenshot baselines keep their own rule.

### To close before the mode is switched on

- **G1**: Light checks that never start, or go red for a foreign reason, have no way out.
  - A start answered by an error or a timeout counts as carried out, and in `DFXswiss/agent` the next job comes after 6 hours.
  - Only in the two repositories where the job `rerun` never comes, a check that a failing runner turned red gives the job `fix_checks`, whose text forbids a new run, so the same job returns without an end; elsewhere one new run comes first.
  - Repaired by #4696: a start that brought no run is recovered once, and where nothing makes the checks green by itself the job `ask` comes after 15 minutes, or at once when the recovery brought no run either.
    For missing light checks those 15 minutes count anew from the hub's newest start or recovery of them (step `checks`).
  - The hub also starts a light run once more that a proven failure of a runner or of GitHub ended, except where the platform's own CI controller already repeats it.
  - For every other foreign cause `fix_checks` names a way that ends: the cause and its proof in the pull request's text, then one new head ([ADR-1467](adr/1467-coordinator-triage-of-red-checks.md) section 2).
- **G2**: A few minutes of failing merge calls stop the merge of a pull request for good.
  - Three requests fail within about 2 to 4 minutes, the link is stopped, and a new head does not start it again.
  - Three quick failures use up the hub's Ready of a head in the same way.
  - Repaired by #4697: a failure that passes by itself counts against no head, a new head starts the link again, and a failed Ready is sent again after growing waits, since #4748 also without a link.
- **G3**: The coordinator does not know a stopped, queued or running merge.
  - After 1 hour it asks the session for a new head, which repeats checks or reviews and cannot merge either.
  - After an outage of more than 1 hour that job comes at once, because the time of the step is kept while the facts are stale.
- **G4** (repaired by [ADR-4700](adr/4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md)): A silent session or a left job can hold a pull request without a limit.
  - The open turn of the session has no limit once the head has a Review 1.
  - The replacement of a session that does not take its job, and the repeat of a job left behind, wait for work on other pull requests of the task.
- **G5** (repaired by [ADR-4718](adr/4718-every-round-of-a-pull-request-counts.md)): The limit of rounds bounds nothing.
  - A fix inside the review job counts no round, and the job `ask` sets the count to zero.
  - A pull request that never converges runs reviews without an end, and nothing shows it.
- **G6**: An error in one pull request stops every pull request of its task.
  - They share one transaction, so an exception takes back every decision in every pass, with only a line in the log.
  - Repaired after this investigation by a savepoint around each part of the decision and a count of the failures that is shown and audited ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "One failing pull request stops no other").
- **G7**: Switching off is no clean way back.
  - The setting of the workgroup leaves every enrolled task in the mode, where abandoned jobs are no longer repeated and the guard of open pull requests stays away.
  - Repaired after this investigation by the job `coordinator.withdraw` ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "The way back").
- **G8**: An open pull request of a closed task in the mode is worked on by nobody.
  - The sweep skips closed tasks, and the guard counts the mode as somebody who works on it.
  - Repaired after this investigation: the guard counts the mode only while the task is open (the same addendum).
- **G9**: The step costs too much beside the work of the whole platform.
  - One push to the base decides every pull request of a task once per pull request, inside the workers that build the facts.
  - Closed pull requests are read again in every pass, and the time of a pass is recorded nowhere.
  - Repaired after this investigation by the job `coordinator.step` and the figures of `passes.py` ([ADR-3487](adr/3487-a-finished-pull-request-is-decided-at-once.md) point 5); the effect under load is not measured yet.
- **G10**: Nothing tests the whole way or many tasks at once.
  - Each test sets up its own start, and at most five pull requests of one task are tested together.
  - One test sweeps a hundred tasks with one pull request each and expects a job for every one (`test_coordinator_timing.py`), but no test measured the time of that pass.
  - Repaired after this investigation by a repeatable trial of the whole way with disturbances, up to 100 tasks with 10 pull requests each (`scripts/coordinator_trial_all.sh`, #4695).
  - The time of each pass is judged against its interval in the trials `fast` (5 tasks), `timed` (13 tasks with every disturbance) and `wide` (100 tasks without the disturbances).
    The set `full`, 100 tasks with every disturbance, only shows its times.
  - The trial stands only for what it simulates; its result is no part of this document.

### To repair next

- **G11**: The author's own turn holds Review 1 for up to 1 hour after the last push.
  - Repaired by #4702: the main session's own turn holds it for 10 minutes after its last write of a head (`OWN_TURN_WAIT`); a subagent that builds the head keeps the hour.
- **G12**: A session has no way to go on when the hub orders nothing for a finished head.
  - Repaired by #4702: 15 minutes after a review fell due without a job the session may start it itself, once ([ADR-3486](adr/3486-every-pull-request-of-a-task-is-driven-in-parallel.md) point 10).
- **G13**: The rest of a person's instruction is not continued once a job of the hub was delivered.
  - Repaired by #4702: only a job handed over after the reported turn ended leaves an early stop to the mode ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "An early stop no job continues").
- **G14**: After a restart of the runner, jobs that shared one prompt can be handed out twice.
- **G15** (repaired by [ADR-3486](adr/3486-every-pull-request-of-a-task-is-driven-in-parallel.md), amendment of 2026-12-31): A task has no queue for heavy runs, so ten green pull requests get ten jobs while one run at a time is allowed.
- **G16**: The closing job is a turn without work, because the hub writes the record and Ready itself.
- **G17** (repaired by ADR-3486, amendment of 2026-12-31): A base that is red itself gives one useless job per pull request every 2 hours.
- **G18** (repaired by ADR-3486, amendment of 2026-12-31): A migration that no longer fits the base is found after both reviews, and its rename loses them.
- **G19**: Two pull requests that name each other in `Merge order` wait without an end.
- **G20** (repaired by ADR-4700): A review subagent that waits for a device counts as a running review, and a second one is ordered beside it after 4 hours.
- **G21**: Two rules carry a review to a new head, one of the mode and one of both ways, and they can disagree.
- **G22** (repaired by ADR-4700): At 20 live sessions of a task and no free device, a further review is refused and the refusal counts as a try.

### Small

- **G23** (repaired by ADR-4700): A job held back behind an open turn is audited as `undelivered`.
- **G24** (repaired by ADR-4700): The reason `person_asked` is shown although a session got the job.
- **G25**: The head of a fork waited for its checks without a limit or a signal.
  - Closed on 2026-12-31: after 15 minutes it names the person who has to go on ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "A branch in a fork gets no light checks from the hub").
- **G26**: A change of the responsible task starts the state of a pull request anew.
  - Repaired after this investigation: the new task goes on from the state kept for the same head ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "The way back").
- **G27**: No alert was found that uses the late and silent steps.
  - Closed on 2026-12-31: the alert rule `agent-hub-coordinator-standstill` fires once the count of a cause stays above 0 for 5 minutes (`agent_hub.coordinator.standstill`); it also counts the decisions that keep failing (G6).
- **G28**: One webhook delivery that always fails would hold every later one; no such delivery was found.

## What no test could show here

- The budget of GitHub and the time of real sessions exist only in production.
- The figures of the audit come from one workgroup.
