# ADR-5456: The hub starts the task that repairs an ignored row

Status: Accepted (2027-01-02), under rule [E-105](../KONZEPT.md#e-105): an event starts the work, and a timer stands behind it only as a safety net.
It amends points 2, 4 and 12 of [ADR-2778](2778-a-session-assigns-who-repairs-an-ignored-entry.md) and the consequences of [ADR-3374](3374-a-new-ignore-of-a-test-row-names-its-repair-task.md).

- [KONZEPT](../KONZEPT.md): [E-105](../KONZEPT.md#e-105), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: A task that `task.capture` assigned to an entry of a repository's lists gets its session from the hub.
  A captured one starts at once, a named one after an hour without a session while its row is ignored.

(Numbered after its pull request, `adr/README.md`.)

## Context

- `task.capture` only stored the new task: no session, no prompt, and nobody was told.
- ADR-3374 asks that an ignore names an open task, not that anybody works on it.
- On 2027-01-01, 22 heavy runs were red on `develop` of DFXswiss/agent, and 14 of them named a task that never had a session, some for a week.
- So a row stayed red until its ignore ended, and the next session ignored it again.

## Decision

1. **The job `tasks.repair_starts` starts such a task** (`agent_hub.tasks.repair_starts`), when the task is open, never had a main session or a prompt, and its repository is listed and coordinated:
   - at once, when the operation that assigned the entry also captured the task; the registration wakes the job after its commit;
   - one hour after the assignment otherwise, while the row is ignored on `develop` in the hub's stored lists ([ADR-2784](2784-the-hub-reads-the-lists-of-test-runs-and-response-times.md)) and its last run did not pass.

   A captured task that has to wait, for a place or a lock, stays due for one day without a look at its row, which may not be on `develop` yet; after that the second rule holds for it too.
   Each list of `develop` the hub stores wakes the job after its commit, also when the mirror process stored it, so a row that is ignored later starts its task at once.
   So does every change that may let the hub start a task again or no longer: a task opens again or has another handling or rights profile, a repository's coordination changes, or the membership log grows.
   Only time passes without an event: a pass begins with the next hour, end of a capture's day or end of an ignore the pass before knew of, and the look every five minutes stands behind it.
   What that look finds although an event named it more than half a minute before is logged as a defect of the event's path.
2. **The session is the one a first prompt creates**, for the owner of the task, who must still have the right to write in the workgroup.
   Program, model and device follow the same rules, and the task is in progress from then on.
   Its first transition has the reason `platform_row_repair`, which the audit row `session.requested` of the hub repeats.
   The session that assigned the entry bounds the start (`agent_hub.tasks.repair_due`, amendment of 2027-01-02):
   - it works for the owner of the task, whose model access the start uses;
   - the rights profile of the task lies within its own, as that of a subagent does; a captured task takes the profile of that session;
   - a profile without the operations a repair needs starts none.

   A task outside these bounds stays one nobody started, and a person starts it with a prompt.
3. **Once, and a few at a time.**
   A main session of any kind ends the rule for that task for ever, so no task is started twice and none that a person started is touched.
   A session that fails before its order is done is tried again by the platform's own attempts, within their limits, as one with a prompt is.
   These attempts asked for a prompt, and the order is none, so they count it now (`agent_hub.sessions.prompts.order_unanswered`).
   Three of these tasks are at work in an organization at the same time, whichever of their main sessions it is, also one of those attempts; once one rests, the next one starts.
   A session that could take its order for an hour and did not holds no place any more, so it cannot keep the others waiting for ever; if it takes the order later, one more than three work for that time.
   A task without a place says so (amendment of 2027-01-02, [E-106](../KONZEPT.md#e-106)): its record is `pending/repair_place` with the time its start became due, and it ends with the start or once the task is no longer due.
   The start of a named task is due from the hour or from the stored list that ignores its row, whichever came later, that of a captured one from its capture.
   The record names the beginning of the newest unbroken stretch in which at least one row that the task may repair waited (`agent_hub.tasks.repair_due.began`).

   The job alone decides whether a task waits and since when (`agent_hub.tasks.repair_due.waits`), with the condition it starts a task by, in its pass.
   It looks at the waits without a lock and decides nothing by that look, because another hub may store or end a wait meanwhile.
   Where the look finds a change, it takes the audit lock first, decides for these tasks alone again by the rows and the time of that moment, and writes that answer to `hub.task_attention.repair_since`, at most twenty tasks to a transaction.
   So of two passes the later one always decides by what the earlier one wrote; a list stored after the decision wakes the job again.
   Every refresh of the record, also in a request, reads that column with the row it reads anyway, and works nothing out: its cost does not grow with the assignments of the task ([E-87](../KONZEPT.md#e-87)).
   It shows the wait while the task is idle, has no main session and no prompt, and nothing stronger names it, so a start or a prompt ends it at once; the close of the task empties the column.
   A stronger reason, such as the person the task is assigned to, takes the place of the wait in the record; the column keeps the beginning, and the wait shows again after it.
   A hub of the release before writes the wait into the record alone, also beside the new one: a record that says the wait without a stored beginning goes on with its own `since`, in every refresh, until the next pass stores or ends it.
   The job writes an end to the column and the record in one transaction and names it to the refresh, so a wait that ended never looks like such a record.

   The current rows and the stored beginning decide, never older versions of the rows.
   While a wait is stored, only exact times begin a new one: every row expired or ended before the next hour or capture began, also when no pass ran in that gap.
   Times that touch or overlap are one wait, and so are a wait past the day of a captured task, one whose list is stored again, and one that a list hands from one row to another.
   An assignment whose row is not on `develop` asks for nothing but the day of its capture.
   What a stored list ends is seen by the pass its event wakes, which ends the stored wait; the next one begins no earlier than the record that followed.
   The time shown is inexact where no look saw a change, because nothing stores when a row was first listed or when a right changed:
   - a row that one list ends and a later one brings back before one pass counts as waiting all the time, and so does one whose ignore ended and was extended before one look;
   - the hub stores the two lists of a commit one after the other, so a pass between them may end a wait that the second one goes on with;
   - a list stored after the hour of a row and before the first look dates the wait, which the pass at the hour prevents;
   - an assignment counts as it may start the task now;
   - after a wait that ended behind a stronger reason, the next one begins no earlier than that reason.

   Each pass of the job also looks at every stored wait, so the event that ends it, such as a list without the row, ends the record as well.
   When the hub may start the task again after a right or the coordination was lost, the new wait begins no earlier than the record between the two, which says when the first one was found over; a loss that no pass saw leaves no trace.
   The state of the task stays `idle`, because nothing of it runs or waits yet.
4. **The order is a notice of the kind `note`** (`agent_hub.notices.row_repair`), as in [ADR-4983](4983-the-hub-orders-the-repair-of-a-red-branch.md) point 6, because the hub has no key and writes no prompt.
   It names the repository, the list and the row, and says that the cause is repaired and never the test loosened.
   A task may have rows that several sessions assigned, and point 2 holds for each assignment by itself: the order names the rows whose assignment lets the hub start the task.
   Every other row stands beside them as left out, with its reason, and is not counted as ordered; where none is left to order, the text asks for no repair, only for an answer that names them.
   The assignments are judged each time the order is listed, so a later session gets what holds then.
   That request reads and judges the newest 100 assignments of the task at most, and the text names at most ten rows ([E-87](../KONZEPT.md#e-87)).
   It counts nothing and only says where there are more: more ordered rows, more rows left out, or assignments nobody judged.
   A row the task may repair behind 100 newer assignments that are left out is therefore not ordered, and the text says that only the newest were judged.
   It is listed while the newest main session of the task waits for its first input, and the turn that session starts with it ends it.
   A later session the platform starts for the same task gets it again, once; a prompt of a person in the task ends it for good.
   A device reports the order of a session of its own that is the newest main session of the task; every other ID gets the answer of an ID nobody has, and so do the orders of [ADR-4983](4983-the-hub-orders-the-repair-of-a-red-branch.md).
5. **Nothing new is stored for the start and the order.**
   The session, its transitions and the prompts of the task say everything about them.
   Only the beginning of a wait is stored, in one nullable column with a partial index (migration `20270102084000_task_repair_since`, amendment of 2027-01-02): nothing else keeps it while a stronger reason stands in the record.
   That index also holds the records that say a wait without a stored beginning, so the job finds them.
   The index `entry_repair_task` finds the rows of one task, the newest assignment first (migration `20270102084100_entry_repair_task`).
   It is built concurrently, after the transaction of the other migrations: a registration writes `task_attention` before and after `entry_repair`, so no transaction holds both for a migration.
   The step `20270101060003_task_attention_lock_order` takes `task_attention` together with the other tables this release changes, because a running hub reads them in the same transactions.
   It takes every mode the next steps ask for without waiting, `task_attention` also in the weaker one: while a writer waits, PostgreSQL 16 refuses such a request even to the holder of a stronger lock.
6. The task that asks still never waits for the repair.
   No ignore gets longer, no check weaker, and no setting or switch turns this on.

## Consequences

- Each such task costs the turns of a model of its owner, at once instead of when somebody finds it.
- The pass runs every five minutes, at the next time that changes what a row asks for, and after each event that point 1 names and each rest of a task it started.
  Beside its starts it asks three statements, and a fixed number for each twenty tasks that wait, some of them again under the audit lock where a wait changes.
- A wait that begins shows with the next pass, which its event wakes, not within the request that made the task due.
- The hub reaches a task through `hub.entry_repair` only.
  One that stands in the line of an ignore without an assignment of `task.capture` is in none of its tables, so it is not started; the texts ask for the assignment first.
- A session reads the title of its captured task, not its text, so the order tells it to look at the row itself.
- Tasks of the other handling, such as a monitor, and entries that name a pull request are left alone.

## Alternatives considered

- **Refuse an ignore whose task has no session**: refused, it holds back a pull request that did not cause the failure.
- **Start the task in the registration**: refused, the start chooses a device, and a request does not wait for that.
- **A mark in `hub.entry_repair` for started and told**: refused, it repeats what the session and its transitions say already.
- **Start a named task at once**: refused, the one who names it may be about to start it or to write to it.
