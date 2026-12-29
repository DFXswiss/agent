# ADR-4405: The platform knows the true head of a pull request, and an admin passes its review rules

Status: Accepted (2026-12-29), under rule [E-102](../KONZEPT.md#e-102): the platform is never stricter than GitHub for merges and comparable actions.
It amends [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) ("Ready, checks and comparable actions"), [ADR-889](889-one-ci-start-rule.md) and [ADR-902](902-no-ci-before-review-1.md) for the start of the platform's own checks.
It amends [ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md) for what an orchestrator may start, and [ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md) for how often a read is registered.
It also amends the rules of [pull-request-records.md](../pull-request-records.md) on the head and the task a review record is checked against.

- [KONZEPT](../KONZEPT.md): [E-102](../KONZEPT.md#e-102), [E-76](../KONZEPT.md#e-76), [E-91](../KONZEPT.md#e-91), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: another head than the kept one refuses no review record and no start until an observation the hub makes anyway names a different one.
  A task of an admin records a review of any task's pull request, and an admin starts exactly the named checks of a head without its Review 1, all of it audited.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-28 a pull request in a repository the organization does not list, with its head branch in a fork, could not get past the platform.
Three refusals held it, while GitHub would have let an administrator act:

| Refusal | Where | What it was |
| --- | --- | --- |
| `not_core` for a review from a second task | `src/agent_hub/operations/review_records.py`, `_outside_refused` | an intended rule with a false text and no way past it |
| `stale_head` for the head GitHub showed | the same function; `src/agent_hub/records/outside.py`, `note` | a defect: only a registration moved the kept head |
| `ci_start_not_kept`, `404`, `403` for a start | `src/agent_platform/cistart.py`; `src/agent_hub/cistart/store.py` | a gap: only core pull requests were known |

The hub's reader read the pull request again and again, but it never took the head it read into the row the records are checked against.
The text of the first refusal said that the hub keeps no row, although it kept one of another task.

## Decision

### The kept head follows GitHub

1. The row of a pull request outside the core repositories (`hub.pull_record_pull`) takes the head from three sources.
   They are the registrations of a creation, push or rebase, the hub's own read, and a read of the session that gives an accepted verdict.
2. No verdict and no start makes anybody read GitHub ([E-93](../KONZEPT.md#e-93)).
   Only the reads the hub's background synchronizer makes on its own schedule count as an observation of the hub.
3. A read moves the head only when it began after every read and registration the row keeps, and at the earliest five minutes after the last registration.
   Within those minutes GitHub may still show a read the head from before the push.
   So no read moves the row back, and a read writes no new row, no task and no workgroup.

### What a session's read proves

1. The runner names with a verdict's record the newest `github.get_pull_request` of the same task and pull request, with the head GitHub showed.
   This is the way for a repository the hub's App may not read, and for a head branch in a fork.
2. The hub verifies by its own rows that the operation belongs to the organization and the session's task, that it is a finished read, and that it was a read of exactly this pull request.
   The last follows from the opaque tag of its registration, which equals the tag of the row's newest registration.
   Two tags are comparable only within one workgroup and key epoch.
   Where the newest registration has none to compare - an admin's task of another workgroup, a newer key, a row from before the tag was kept - the device's word that it read this pull request counts, as it does for the head.
   Its time is the hub's own time of accepting the operation, before GitHub was asked; no device's clock decides.
3. The hub does not verify the head: it is the word of the device, exactly as the head of a registered push is.
   The read therefore gets the trust of a registered push and no more.
   It never counts as an observation of the hub (`head_read_at`), and the hub's next read corrects it.
4. The head moves only in the transaction that accepts the verdict, after every check of the rights and of repetition.
   A refused or repeated verdict moves nothing, and the audit row of the accepted one names the head the row left (`review_record_moved`).

### A verdict at a head the hub does not keep

1. Another head than the kept one refuses nothing by itself, in a core repository and outside them, for a review record and for a visual review record.
2. A session's read as above takes the verdict's head at once.
3. Otherwise the hub answers `503 unavailable` with `Retry-After`, stores nothing of the verdict, and the runner sends the same registration again.
   It keeps only when that registration first came (`hub.pull_record_wait`), so neither a restart nor other verdicts move the end of the wait.
4. `stale_head` answers only when an observation of the hub that began after the verdict first came names another head, or when the hub read the pull request as merged at another one.
   The refusal names the kept head and the next step.
5. The wait ends after 3 minutes, and at once where the hub's newest read named the verdict's head already or the hub does not read the pull request.
   The record is then stored at the head it names, and its audit row names the head the hub still keeps (`review_record_unseen`).
   A review record is then of a kind of its own, `unseen_review`, which every count, carry-over, Ready and merge passes over and which releases no check.
   It changes no column of the pull request's row, so it makes nobody read GitHub and moves no row's turn.
   A visual review record stays of its kind, since it is read for the kept head alone.
   The answer says so: `counts` false with the head the hub keeps, and the sentence that names what brings the head.
6. The transaction in which the hub's row takes that head asks whether a verdict of this moment would be accepted there, and only then writes the `review` with the same facts, giver and findings beside the unseen record, which stays as it is.
   One function holds that rule for the verdict and for this confirmation (`agent_hub.records.guard`): the task may give the record now, the head is not known to change no file, and no record of the run counts there.
   In a core repository the hub's reader and a delivery move the head, outside them a registration, the hub's own read and a session's read do.
   The confirmed record has the time of the confirmation, as a carried one has the time of its carry, and its to-dos enter the count of the row then.
   A record the rule refuses stays history: a later read that only finds the same head again does not ask anew, and the record holds no run at the kept head.
7. A second record of the same run at that head is refused as `review_recorded`: the first one stands.
   Outside the core repositories the same verdict given again, with the same count per class and a newer proven read of its session, stores no second record, but takes the head and makes the stored one count (`review_record_confirmed`).
   In a repository the hub cannot read, the record counts only by this second verdict or by a registered push, and by nothing else.
   The second verdict needs a read that began at least five minutes after the last registration, so the runner registers every `github.get_pull_request` outside the core repositories that showed a head, also a second one of the same head.
8. A head the hub's newest read found without a changed file is refused as `no_change_yet`, whether the row keeps that head already or not.

### Who gives a review record

1. The records of a pull request outside the core repositories come from the sessions of its task.
   A verdict from another task is accepted without a record as `other_task`, and its text names the task the pull request belongs to.
   While the records decide, no review comment takes the place of that record.
2. A session whose task belongs to an active admin of the organization gives the record of any task's pull request of that organization.
   The record names the giving session and task and decides as one of the pull request's own task; its to-dos open there.
3. The audit row of such a verdict names the pull request's task and the admin.
4. `not_core` stays for a pull request the hub keeps no row of, and says how it gets one.

### The start of the platform's checks

1. `pr ci-start` starts the checks of a pull request outside the core repositories too, judged by its row.
   The command finds the workgroup by itself.
   The checks are charged to one workgroup, the one the CI controller attributes them to: that of the session that created the pull request.
   Every start there, an ordinary one, one past the review rule and a rerun, counts only in that workgroup.
   The row keeps it (`created_wg_id`), since its own workgroup follows every later push, and the hub refuses a start in another one as `other_workgroup`.
   Where no session created the pull request the hub does not know it and stores the start for the row's workgroup.
   Either way the device reads the workgroup with the start, the controller ends one of another workgroup than the bearer's as `other_workgroup`, and `pr ci-starts` shows that reason and what to do.
   The controller keeps that workgroup with the taken start over a restart and starts nothing while the head is attributed to another one.
   An ordinary start there stands in a list of its own (`outside`), so a controller that does not compare the workgroup gets none, and the start expires.
2. An admin of the organization starts checks, and reads the starts, in each of its workgroups that is not archived.
   This is the reach an admin already has for a workflow run; who may read an archived workgroup as its member still reads its starts.
   The audit says `by_admin` where only that role let them ask.
3. A start of another head than the kept one is stored and waits for that head (`awaits_head`), for an ordinary start, one past the review rule and a rerun alike.
   No device gets it before the hub keeps the head.
   It ends as `not_the_head` once an observation the hub made after the start names another head, and as `expired` after one hour.
   A clean Review 1 record that does not count yet is enough to store an ordinary start, never to release its checks (`awaits_review`): no device gets it before a clean Review 1 record of the head counts.
   When the record is not confirmed, the start expires.
4. `past_review` (`--past-review`) starts the checks of a head without its Review 1.
   Only an admin gives it, explicitly.
   The start is stored and audited as `pr.ci_start` with `passed_over` `review1_missing`; when the review was there, it is an ordinary start.
5. An agent that already acts for its user with that user's right may give it on the user's order: a local agent and the hosted orchestrator ([ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md), ADR-2807).
   The audit names the admin and the agent.
   The session of a task and its subagents hold no such right and stay refused (`mode_needs_instruction`), and the refusal names this way.
6. The CI controller lifts its hold for exactly the checks the start orders, at exactly that head and definition, and only when the start's workgroup bears the head's run.
   The rule is: a release starts one check under one key, once, and never moves (`agent_runner.ci.controller.Exemption`).
   The controller writes into its ledger that the release is spent on this key before it asks the runner to start the check, and a ledger that cannot be written starts nothing.
   Afterwards it only asks the runner for the same key again while the answer is missing, also after a restart; the answer, a refusal too, ends the release.
   A new key of the check never has it: the retry of the hub's own schedule, a member's or a session's rerun and every other later start wait for Review 1, or for a new audited start of an admin.
   Several starts of an admin that wait for the same check are one release.
   A head that ends takes all its releases with it.
   The device reads these starts in a list of their own, so a controller from before this decision takes none, and the start expires.

## Limits

- The start past the review rule passes over that one rule.
  The open pull request, its current head and an open start of the same head stay conditions.
- The review stays missing for Ready and for the hub's merge; a person passes over it there with their own act ([ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md)).
- It starts the platform's own checks only.
  A GitHub workflow is started with `workflow-run start` or a person's act.
- Whether the platform's controller serves a repository at all is the setting of the controller.
  A start in another repository expires after one hour.
- A session's `ci.rerun` outside the core repositories stays refused (`not_ended`), because the hub keeps no ends of its checks.
- A pull request nobody created, pushed to or rebased through the platform has no row, so it has neither a record nor a start.
- An open row the hub reads and nobody works on is read every 30 minutes, so a start of a head pushed past the platform may wait that long.
  Where the hub cannot read the repository, only a session's read with a verdict or the next registration moves the head.
- A session's read within five minutes of the newest registration moves nothing, since GitHub may still show the head from before the push.
  Where the hub reads the repository, its next read confirms a record stored in that time.
  Where it does not, the record stays without effect until the session does what the answer says: read the pull request again after those minutes and give the same verdict once more.
- A verdict without a finished read, also every verdict of an older runner, moves no head either; in a repository the hub cannot read its record counts only after a registered push names the head, or a verdict of a newer runner repeats it.
- A record of a task the pull request no longer belongs to, or of a head that was found without a change when the hub took it, never counts by a later read; the review is given again.
- A check an admin released that ends with a fault of the platform is not retried without Review 1: the admin starts it again.
- When the runner lost what it knew of a key, asking for the same key again can run that check a second time, never another one.
- Every read of a pull request outside the core repositories writes one opaque row at the hub, also when it shows nothing new.
- A repeated verdict with another count of a class than the stored one is `review_recorded` and moves nothing: the hub does not choose between two results of one run.
- A device that lies about the head of a read, or about the pull request it read where no tag can be compared, can move the row to a false head, as it can with a registered push.

## Alternatives

- Take the head from the review itself, without a read behind it: nothing would show that the session ever read this pull request.
- Read GitHub because a verdict or a start names another head: E-93 leaves reading to the background synchronizer, and the wait needs no exception to it.
- Refuse the verdict when the wait ends: the platform would then refuse a true head for the one reason that it had not looked yet.
- Mark an unseen record in a column of the ordinary `review` row: `hub.pull_record` is append-only, so the mark could never be taken back, and every reader of today and of the previous hub code would count the row until it learned the column.
- Keep a row for every pull request a session reads: the hub would learn in clear which outside repositories a session only reads ([ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md)).
- Release every check of the head with an admin's start: starts that nobody ordered would then run without a review.
- Let the hub's retry of a released check keep the release, as this decision first did: the release then moves from key to key, and a crash between the start and the ledger's write gave it to a member's rerun.
- Confirm every unseen record of a head the hub takes: a review of an empty diff, or of a task that lost the pull request, would then decide although the same verdict is refused.
- Let the runner register a second read only when the first cannot count: whether it can depends on registrations and reads the device does not know.
- Let the session of a task start checks past the review rule on an order it names: the hub cannot verify that order, and a session holds no right of its user.
- Give the record of another task's pull request to everybody: a review would then decide for a task whose members never asked for it.
