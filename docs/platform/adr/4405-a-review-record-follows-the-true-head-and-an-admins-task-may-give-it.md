# ADR-4405: A review record follows the true head of a pull request, and an admin's task may give it

Status: Accepted (2026-12-29), under rule [E-102](../KONZEPT.md#e-102): the platform is never stricter than GitHub for merges and comparable actions.
It amends [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) ("Ready, checks and comparable actions") for who gives a review record, and [ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md) for how often a read is registered.
It amends [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) for when a head outside the core repositories is compared with an earlier review.
It also amends the rules of [pull-request-records.md](../pull-request-records.md) on the head and the task a review record is checked against.
[ADR-4463](4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md) (2026-12-30) carries out the third refusal of its context, the start of the platform's checks.

- [KONZEPT](../KONZEPT.md): [E-102](../KONZEPT.md#e-102), [E-76](../KONZEPT.md#e-76), [E-91](../KONZEPT.md#e-91), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: another head than the kept one refuses no review record as outdated until an observation the hub makes anyway names a different one.
  A verdict nobody could decide after a wait of three minutes is refused with a reason of its own and the step that works, and a task of an admin records a review of any task's pull request.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-28 a pull request in a repository the organization does not list, with its head branch in a fork, could not get past the platform.
Three refusals held it, while GitHub would have let an administrator act:

| Refusal | Where | What it was |
| --- | --- | --- |
| `not_core` for a review from a second task | `src/agent_hub/operations/review_records.py`, `_outside_refused` | an intended rule with a false text and no way past it: repaired here |
| `stale_head` for the head GitHub showed | the same function; `src/agent_hub/records/outside.py`, `note` | a defect, only a registration moved the kept head: repaired here |
| `ci_start_not_kept`, `404`, `403` for a start | `src/agent_platform/cistart.py`; `src/agent_hub/cistart/store.py` | a gap, only core pull requests are known: repaired by ADR-4463 |

The hub's reader read the pull request again and again, but it never took the head it read into the row the records are checked against.
The text of the first refusal said that the hub keeps no row, although it kept one of another task.

## Decision

### The kept head follows GitHub

1. The row of a pull request outside the core repositories (`hub.pull_record_pull`) takes the head from three sources.
   They are the registrations of a creation, push or rebase, the hub's own read, and a read of the session that gives an accepted verdict.
   Since 2027-01-02 a fourth is what GitHub named to the hub already (section "The head GitHub named to the hub already").
2. No verdict asks for a read of GitHub ([E-93](../KONZEPT.md#e-93)).
   Only the reads the hub's background synchronizer makes on its own schedule count as an observation of the hub.
3. A read moves the head only when it began after every read and registration the row keeps, and at the earliest five minutes after the last registration.
   Within those minutes GitHub may still show a read the head from before the push.
   So no read moves the row back, and a read writes no new row, no task and no workgroup.
   A read of a session that named the head the row keeps already counts among them, too: the accepted verdict keeps its time (`head_confirmed_at`).
   Else a verdict of another task that names an older read, and arrives later, would bring back a head GitHub has left.
   So does every read of the hub that showed a head, also one of the hub code before this decision, which writes only `read_at` and `facts`; one that failed or showed no head counts for nothing.
4. No read changes the time of the newest registration; the hub's own read keeps its time apart (`head_moved_at`).
   A registration that arrives after the hub read its head is therefore compared with the earlier registrations alone and still gives the row its task.
5. While a session's read alone names the head, that time stands in `registered_at`, and `head_at` is 1970.
   The previous hub compares the reviews of every row whose `head_at` lies within a day, and that comparison reads GitHub.
   Its own condition leaves such a row out, so a verdict makes nobody read GitHub after a rollback either ([E-93](../KONZEPT.md#e-93)).
   The hub's own read of the head puts the time back.
   So does a registration that names it, also one that arrives late: `head_at` is then the time its own operation ended, so later registrations are ordered as on every other row.
   A registration the previous hub writes meanwhile is compared with the true time by the trigger `pull_record_pull_registered`, so its order is that of every other row.

### Every time the row keeps

"Previous hub" is the hub code before this decision: it wrote the rows before the migration, runs beside this one during a deployment and again after a rollback.

**The invariant:** a time of a read counts for the kept head only while it was written for exactly that `head_sha`, whichever version of the hub wrote the head since.

One rule keeps it: the write that changes `head_sha` takes every time of a read that names no head of its own away from the row.
The trigger `pull_record_pull_left` does it in the same row write, since it sees the old and the new `head_sha` of every writer.
Only a time that this very write sets stays, because it belongs to the new head.
The newest time taken away becomes `left_read_at`, which orders the reads among themselves and never keeps a registration from taking the head.
The hub's newest read is no such time: it carries its SHA beside it, in `facts` or `head_observed`, and is compared with `head_sha` wherever it could keep the head.

| Time in `hub.pull_record_pull` | This hub writes it | The previous hub writes it | Orders the reads |
| --- | --- | --- | --- |
| `head_at` | a registration; 1970 with a session's read that moves the row, until its own read of the head | a registration | yes, and a read counts only five minutes after it |
| `registered_at` | the time of the newest registration, while a session's read alone names the head; null otherwise | the trigger `pull_record_pull_registered` empties it with a newer registration | yes, in the place of `head_at` |
| `read_at` while `facts` names a head | its own read, when it ends | its own read, when it ends | yes |
| `head_observed_at`, with the head in `head_observed` | the trigger `pull_record_pull_observed`, when a read without a head empties `facts` | the same trigger | yes |
| `head_read_at` | its own read that named the kept head, with its start | the trigger empties it with a new head | yes, and it alone answers `stale_head` for an open pull request |
| `head_seen_at` | a session's read that moved the row, or since 2027-01-02 GitHub's time of the head it named to the hub | the trigger empties it with a new head | yes |
| `head_confirmed_at` | a session's read that named the kept head | the trigger empties it with a new head | yes |
| `head_moved_at` | its own read that moved the row or first confirmed a session's head | the trigger empties it with a new head | no need: `head_read_at` is as late |
| `left_read_at` | the trigger `pull_record_pull_left`, with a new head | the same trigger | yes, and that alone |
| `read_at` while `facts` names no head | a read that failed or showed none | the same | no |
| `created_at`, `updated_at`, `read_due_at` and the times of Ready, the light checks and the merge | with the change they name | the same | no, they do not say what GitHub showed |

How the invariant holds for each, under the writes of both versions:

| Evidence | Its head | A write of either hub changes `head_sha` | A write keeps `head_sha` |
| --- | --- | --- | --- |
| `head_read_at`, `head_seen_at`, `head_confirmed_at`, `head_moved_at` | the kept one | emptied, unless this write sets it for the new head | stays true |
| `read_at` with `facts` | in `facts` | stays, and counts only where that head is the kept one | the same |
| `head_observed_at` | `head_observed` | the same | the same |
| `head_at` of 1970 with `registered_at` | the kept one, named by a session's read alone | only a session's read sets it; every other write ends it | ended by a newer registration of that head, however late, or the hub's read |
| `left_read_at` | none | takes the newest time emptied | unchanged |

The three triggers change only the row being written, before it is written, and run no statement, so none starts another or itself.
They set different columns, so their order does not matter.
`tests/platform/hub/contexts/test_records_head_histories.py` checks the invariant and the rules below after every step of drawn histories, with the statements of both versions.

What an older observation that arrives late does beside newer evidence, by one rule in SQL (`outside._NEWEST`) and in Python (`Held.newest`):

| Newer evidence | Session's read of another head | Session's read of the kept head | The hub's own read of another head | Registration that ended five minutes or more before |
| --- | --- | --- | --- | --- |
| a registration, of either hub | moves nothing | confirms nothing | moves nothing | changes nothing |
| a read of either hub that showed the kept head | moves nothing | confirms nothing | moves nothing | gives the task, the head stays |
| a read of either hub that showed another head | moves nothing | confirms nothing | moves nothing | gives the task and the head, the next read corrects it |
| a session's read that moved or confirmed the row | moves nothing | confirms nothing | moves nothing | gives the task, the head stays |
| any read of a head the row has left since (`left_read_at`) | moves nothing | confirms nothing | moves nothing | gives the task and the head |
| a read that failed or showed no head | decided by the evidence before it | the same | the same | the same |

The last column holds for registrations of another head that this hub writes; one of the kept head confirms it and gives the task, and one the previous hub writes always takes the head (see the limits).

A verdict whose read is older than a read of the previous hub is not `stale_head` for that alone, since the row does not say when that read began.
It waits like every verdict at a head the hub does not keep: the hub's next read decides it, and without one it is `head_not_seen`, whose step - read the pull request again and give the same verdict again - works, because the new read is later.

### What the previous hub does with a head only a session's read named

The row names the new head in `head_sha`, `head_at` is 1970 and `registered_at` holds the time of the newest registration, a column that code does not know.

| Statement of the previous hub | What it sees | What it does |
| --- | --- | --- |
| `outside.NOTE`, a registration | `head_at` of 1970, then the trigger | nothing for one that ended no later than the newest one; a later one gives task, head and `head_at` |
| `outside.HELD`, a review record | the new head | stores a record at that head and answers `stale_head` at any other, as after a registered push |
| `review_carry.DUE_OUTSIDE`, the comparison of earlier reviews | a `head_at` older than its day | selects nothing, so GitHub is not asked; `LOCK_OUTSIDE` and `INSERT` follow only a selected row |
| `outside_read.DUE`, the scheduled read | `read_due_at` and `updated_at`, which the move leaves | reads the row in its turn, and sooner after a stored record, as after every record |
| `outside_read.WRITE`, its result | the row by its ID | writes `facts` and `read_at`, no head |
| `outside_ready.READY` and `MARK` | the new head beside the `facts` of its own read | accepts Ready only at the new head and only once its own read showed it |
| `outside_light.MARK`, `PENDING` and `HELD` | the new head | starts the light checks of a clean Review 1 there only once its own read showed that head |
| `outside_merge.BUILD_DUE`, `ROW` and `CANDIDATES`, `requests.OUTSIDE_PULL` | the new head beside the `facts` of its own read | builds and merges nothing before its own read showed that head |
| `outside.BY_NUMBER` and `BY_HEAD`, `store.OUTSIDE_PULL`, a device's question and the page | the new head | shows the reviews of that head |
| `store.OUTSIDE_COUNTS`, a stored record | the new head | counts its merge blockers there |

Records at a head the row does not keep are earlier reviews to that code, as on every row.
After a later registration it therefore compares the newest review of each run with the registered head, as it always did.

### What a session's read proves

1. The runner names with a verdict's record the newest `github.get_pull_request` of the same task and pull request, with the head GitHub showed.
   This is the way for a repository the hub's App may not read, and for a head branch in a fork.
2. The hub verifies by its own rows that the operation belongs to the organization and the session's task, that it is a finished read, and that it was a read of exactly this pull request.
   The last follows from the opaque tag of its registration, which equals the tag of the row's newest registration.
   Two tags are comparable only within one workgroup and key epoch.
   Where the newest registration has none to compare - an admin's task of another workgroup, a newer key, a row from before the tag was kept - the device's word that it read this pull request counts, as it does for the head.
   Its time is the hub's own time of accepting the operation, before GitHub was asked; no device's clock decides.
3. The hub does not verify the head: it is the word of the device, exactly as the head of a registered push is (`outside.note`).
   The read therefore gets the trust of a registered push and no more.
   It never counts as an observation of the hub (`head_read_at`), and the hub's next read corrects it.
4. The head moves only in the transaction that accepts the verdict, after every check of the rights and of repetition.
   A refused or repeated verdict moves and confirms nothing, and the audit row of the accepted one names the head the row left (`review_record_moved`).
5. A read that named the kept head moves nothing and only keeps older reads from moving the row, so one whose end or registration has not reached the hub yet counts as well, on the device's word.
   Only a registration that names another pull request takes that away.
6. A head moved or confirmed this way makes no row due (`head_seen_at` and `head_confirmed_at` are apart from `head_moved_at` and `updated_at`, and `head_at` is put aside).
   An earlier review at the head the row left is compared with the new head ([ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md)) only once the hub's own read names the new head too, because that comparison reads GitHub.
   A registration that names it does the same, however long before the read its operation ended: it is the platform's own word for that head.
   Waiting for the hub's own read instead would leave the reviews behind for good where `pull_records_outside_hub` is off, because the hub then makes no such read.
7. The runner registers every `github.get_pull_request` outside the core repositories that showed a head, also a second one of the same head, since only a read late enough after a registration can count.

### The head GitHub named to the hub already

Added on 2027-01-02 (#5878).
On 2027-01-01 the hub refused six verdicts of one pull request outside the core repositories as `head_not_seen`, although they stood at the head GitHub showed.

1. A webhook delivery or the reader of the covered repositories keeps GitHub's head of an open pull request in `hub.covered_pull`, with GitHub's own `updated_at` ([ADR-4518](4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md)).
   The hub reads that row by its keys (`outside.TOLD_AT`) before a verdict waits or is refused for its head.
2. It decides for the verdict only when the pull request is open there, names exactly the verdict's head, and was updated after every registration and read the row knows.
   What was said before another repository took the name (`name_taken_at`) does not count, and a pull request the hub read as merged takes no head this way.
3. The five minutes after a registration do not apply: they are for a read GitHub may still answer with the old head, while this head is the one GitHub had at that time.
4. The accepted verdict takes the head into the row in its own transaction (`outside.TOLD`), and the row then stands as after a session's read: nothing becomes due for a read of GitHub, and the hub's next read confirms or corrects the head.
5. A registration of an older push may reach the hub after that.
   It leaves the head when GitHub still names the kept head, and both GitHub's `updated_at` and the move of the row are no earlier than the time the hub accepted that push (`outside._TOLD_LATER`).
   The task, the workgroup and the time of the newest registration move all the same.
   The time such a registration carries is the one its end reached the hub, which does not say when GitHub took the push.
   What a head kept wrongly this way costs is named under "Limits".

### A verdict at a head the hub does not keep

1. Another head than the kept one refuses nothing at once, in a core repository and outside them, for a review record and for a visual review record.
2. A session's read as above takes the verdict's head at once.
3. Otherwise the hub answers `503 unavailable` with `Retry-After`, stores nothing of the verdict, and the runner sends the same registration again.
   It keeps only when that registration first came (`hub.pull_record_wait`), so neither a restart nor other verdicts move the end of the wait.
   The wait of 180 s is no maximum of the elapsed time: nothing runs at the hub when it ends, and the first repetition at or after it is decided.
   The runner waits the longer of `Retry-After` (15 s) and its own backoff (1 s doubling to 30 s, a fifth more or less).
   Without that jitter it repeats after 15, 30, 45, 60, 76, 106, 136, 166 and 196 s, so the decision falls after 196 s; it comes at most 36 s after the wait.
4. `stale_head` answers only when an observation of the hub that began after the verdict first came names another head, or when the hub read the pull request as merged at another one.
5. `head_not_seen` answers the first repetition at or after 180 s without such an observation, and at once where the hub does not read the pull request and the read the verdict names cannot move the row.
   It is a reason of its own because `stale_head` would be untrue: nothing the hub knows says that the head is outdated.
   Nothing is stored.
   The refused registration holds no dedupe slot, so the same verdict given again is decided anew, by what the hub knows then and by the session's newest read.
6. Both refusals name the kept head and the next step.
   After `head_not_seen` the session reads the pull request again with `github.get_pull_request`, at least five minutes after its last push through the platform, and gives the same verdict again when GitHub still shows its head.
7. A head the hub's newest read found without a changed file is refused as `no_change_yet`, whether the row keeps that head already or not.
   One function holds the rule of who gives a record, of a head without a change and of a run recorded already, for both kinds of repositories (`agent_hub.records.guard`).

### Who gives a review record

1. The records of a pull request outside the core repositories come from the sessions of its task.
   A verdict from another task is accepted without a record as `other_task`, and its text names the task the pull request belongs to.
   While the records decide, no review comment takes the place of that record.
2. A session whose task belongs to an active admin of the organization gives the record of any task's pull request of that organization, also from another workgroup.
   The record names the giving session and task and decides as one of the pull request's own task; its to-dos open there.
3. The audit row of such a verdict names the pull request's task and the admin.
4. `not_core` stays for a pull request the hub keeps no row of, and says how it gets one.

## Limits

What can still be refused, and the step that works:

- Outside the core repositories a verdict whose read began less than five minutes after the newest registration moves nothing, since GitHub may still show the head from before the push.
  Where the hub reads the repository, its next read may decide within the wait; else the verdict is `head_not_seen`, and a later read with the same verdict works.
- In a repository the hub cannot read, a verdict without a finished read of its task, also every verdict of an older runner, is `head_not_seen` at once.
  The session reads the pull request and gives the verdict again; an older runner is updated first, or a push through the platform names the head.
- In a core repository no session's read counts: a head no completed reconciliation has seen when the wait ends is `head_not_seen`.
  The same verdict works once the hub's reader has seen the head, which it does on its own schedule.
- An open row the hub reads and nobody works on is read every 30 minutes; there the session's read is the way.
- A pull request nobody created, pushed to or rebased through the platform has no row, so it has no record (`not_core`); its review stays a comment.
- A verdict of a task that is neither the pull request's nor an admin's stores no record (`other_task`); a session of one of the two gives it.
- A push the hub accepted before the row moved to a head GitHub named, and that GitHub took after that, loses its head while GitHub's word of it has not reached the hub.
  The hub's read corrects it, but only one that begins at least five minutes after the newest registration (`outside.MOVED`).
  A verdict at its head corrects it sooner only when GitHub updates the pull request again after that registration, since the delivery of that push itself is dated before it and does not count (`outside.TOLD_AT`).
- A registration of an older push that arrives after GitHub's time of the newer head and before its verdict makes that verdict wait, since GitHub's time is then older than the newest registration.
  It errs on the safe side: the wait ends as for every other head the hub has not seen.
- A device that lies about the head of a read, or about the pull request it read where no tag can be compared, can move the row to a false head, as it can with a registered push.
  The hub's next read corrects it where the hub reads the repository.
- A verdict that names no read of its own, also every verdict of an older runner, confirms nothing: a proven read from before it can still move the row.
- A read whose verdict is refused or never given confirms nothing either, since only an accepted verdict writes its time.
- A read of the hub counts from its end.
  A session's read accepted while the hub's was under way, a matter of seconds, is therefore taken for the older one: its verdict waits for the hub's next read, or a new read decides it.
- Where a failed read of the previous hub emptied `facts` before the migration, the head it had shown before is not known any more and orders nothing.
- A late registration the previous hub writes, during a rollback, takes the head whatever is newer, as that code always did.
  It stays until a newer registration, this hub's next read or a fresh read of a session names another one.
  The fresh read needs a verdict that stores a record, so it does not help where both runs are recorded at the true head already.
- A head no registration ever names, such as one pushed outside the platform, has the reviews of the head before compared only after the hub's own read.
  While `pull_records_outside_hub` is off there is none, so such a head needs reviews of its own; before this decision the row never took it.
- Every read of a pull request outside the core repositories writes one opaque row at the hub, also when it shows nothing new.
- A stored record makes the row of its pull request due for the hub's scheduled read, as every record did before this decision (`records/store.py`, `OUTSIDE_COUNTS`).
- The start of the platform's checks of such a pull request is not part of this decision; [ADR-4463](4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md) decides it.

## Alternatives

- Take the head from the review itself, without a read behind it: nothing would show that the session ever read this pull request.
- Read GitHub because a verdict names another head: E-93 leaves reading to the background synchronizer, and the wait needs no exception to it.
- Store the record when the wait ends, as a kind that counts once the hub keeps its head: it was built first and removed.
  Every reader and writer of records and heads then had to know a second kind of review, and an answer "stored" that decides nothing was easy to misread, while giving the verdict again costs the session one call.
- Answer `stale_head` when the wait ends: the session would be told that its head is outdated, which the hub does not know.
- Keep the time of a confirming read in `head_seen_at`: the row would then say that a session's read moved it, which none did.
- Take the time of the previous hub's read into `head_read_at`: it would answer `stale_head`, although nobody knows when that read began.
- Leave `head_sha` at the earlier head while a session's read alone names a new one, and keep the new head in a column of its own: the previous hub would then take the new review for an earlier one and compare it with the head the row still names, which reads GitHub just the same.
- Store the SHA beside each of the four times and compare it in every statement: every present and later statement would have to remember the comparison, while a time that is gone cannot be misread.
- Empty the four times in this hub's statements: the previous hub's statement changes the head and knows none of them, which is how a read of one head came to keep another.
- Take a session's read only where the hub cannot read the repository: a verdict at the true head of a quiet pull request would then wait up to half an hour for the hub's next read.
- Keep the head a failed read empties in the hub's own statement: the previous hub's statement would still lose it, so a trigger keeps it for both.
- Let a session's read make the comparison of earlier reviews due: a verdict would then make the hub read GitHub.
- Keep a row for every pull request a session reads: the hub would learn in clear which outside repositories a session only reads ([ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md)).
- Let the runner register a second read only when the first cannot count: whether it can depends on registrations and reads the device does not know.
- Give the record of another task's pull request to everybody: a review would then decide for a task whose members never asked for it.
