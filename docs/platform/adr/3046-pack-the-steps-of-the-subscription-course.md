# ADR-3046: Pack the steps of the subscription course into one row per subscription and step length

Status: Accepted (2026-12-26), the orchestrator's decision of 2026-12-26 for the open point of V11 (the owner ordered that the orchestrator decides), reversible by the owner.
Amends [ADR-2721](2721-read-the-course-from-prepared-rows-only.md) decision 1 (the place of the step rows); its other decisions stay.
Amended by [ADR-538](538-a-runner-is-only-hardware.md) section 5a (2026-12-27, pull request #3401): a token file is no subscription any more, so the course holds records alone; `hub.operator_course` is empty and stays only for a rollback.
What the points below say of token files and devices describes the time before.

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87), [E-30](../KONZEPT.md#e-30), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: The step rows of the course of `GET /v1/me/subscriptions/summary` are stored packed: one row per record and owner (`hub.subscription_course`) and step length, whose arrays hold every kept step of that length.
  A page of the course reads one row per subscription and length by the primary key and its TOAST chunks, instead of up to 362 index entries spread over the index.
  The writers keep their rule element by element (`hub.course_merge`).

(Numbered after its pull request, `adr/README.md`.)

## Context

After #2721 one point of [V11](../hub-call-inventory/V11.md) stayed open: several requests at once right after a restart of the database with an empty disk cache.
Six at once went over 100 ms in 11 of 72 cases on four cores and up to 289 ms on one ([F-PR2721](../hub-call-inventory/F-PR2721.md)).
Each request read the step rows of ten subscriptions: one index entry per subscription, length and step, up to 362 per subscription for 90 days, spread over the pages of the key in the order the samples arrived.
Cold, each of those pages was a read of the disk, and six requests read them at the same time.
The owner's rule (ADR-1191) is priority 1: every request and every statement within 100 ms, each single one.

## Decision

1. **One packed row per subscription and length.**
   `hub.subscription_course` holds per record, step length and owner the columns `since`, `at`, `general` and `fable`; `hub.operator_course` per device, token file and length the same with `read`.
   Element `k` (from 1) of the arrays is the step that starts at `since + (k - 1) * step`: the value a row of `hub.subscription_step` (`hub.operator_step`) held for it.
   `at` null means the step has no value; the first and the last element always hold one.
   The row keeps every step of its length the step tables kept (`steps.KEPT`): at most 362 elements.
2. **The layout was chosen by measuring** (F-PR3046): the step rows as on develop, blocks of 32, 64 and 128 steps, and the whole kept window per row, each with 200 subscriptions over 90 days, PostgreSQL restarted and the page cache dropped before each read.
   The whole window read the fewest buffers (17 per page of 10 subscriptions against 71 to 81) and was fastest with six pages at once (at most 32 to 35 ms against 49 to 52 ms).
   Blocks of 32 steps read more buffers than the step rows; blocks of 64 and 128 read fewer but kept the spread of the read with six at once.
   A write of the whole window costs more than one of a block (0.77 ms against 0.33 ms in the median, 14.5 KB against 12.7 KB of the write-ahead log), well within the bound of the write path.
3. **The merge keeps the rule of the step rows** (ADR-2721 decisions 1 and 3).
   `hub.course_merge` merges the elements of a sample into the row element by element: an element takes only a sample that is not older than the one it holds (`read` first for a token file), and with `reset` whatever the stored samples give now (the steps of a replaced read sample).
   The steps before the oldest one the length keeps leave the row in the same statement, and so do steps without a value at both ends.
   `hub.course_changes` tells whether a merge changes the row, so the same sample with the same figures rewrites no row and leaves no dead version.
   Every writer - the request's write path within its bound `LIVE`, the gap job, the backfill, the prune, the repair of a replaced read sample, the user deletion, the rehearsal, the backup and its registries - keeps its semantics; only the place of a value changes.
4. **The read** (`stepcourse.RECORD_ROWS`, `FILE_ROWS`) takes per subscription the one row of the span's length by the primary key and unpacks its elements in the span; the answer is the same as before.
5. **The move.**
   The migration `20261226203500_subscription_course` packs the rows of the step tables in one pass of each, a missing step becoming a null element, and empties the step tables.
   They stay, unread and unwritten, so the previous hub code still starts on the schema.
   That code reads the course only from the step tables, and its backfill does not run again, because the cursor `hub.subscription_step_fill` already reads done.
   So after a rollback to it the whole kept course (90 days) is empty, except the steps that new samples write through its write path and gap job, until an operator resets the cursor the way the migration `20261226121933_subscription_step_repair` does, for the records and the token files:
   `UPDATE hub.subscription_step_fill SET record_id = NULL, record_bucket = NULL, records_done = false, device_id = NULL, label = NULL, file_bucket = NULL, file_read = NULL, done = false WHERE id = 1;`
   Its backfill (`subscriptions.fill_steps`) then writes every kept step again from the stored samples; until it is done the course says it is not complete (`history_page.prepared`).
   The newest samples are not moved, so their part of the cursor stays.
   After a roll forward to this code the packed rows are those of the time before the rollback, and the steps the previous code wrote meanwhile are only in the step tables.
   A reset of the cursor alone does not repair the packed rows (Review 2 of #3046 at 959f4cd2): a read sample of a token file that a sample never read replaced in its bucket during the rollback keeps its steps, because an element keeps a read sample against one never read, and the previous code deleted the samples of a user without their packed rows.
   So before this code starts again an operator runs, as the owner of the schema and with the hub stopped, the statement `steps.ROLL_FORWARD`, which empties the packed rows and the step tables and resets the cursor:
   `TRUNCATE hub.subscription_course, hub.operator_course, hub.subscription_step, hub.operator_step; UPDATE hub.subscription_step_fill SET record_id = NULL, record_bucket = NULL, records_done = false, device_id = NULL, label = NULL, file_bucket = NULL, file_read = NULL, done = false WHERE id = 1;`
   The backfill of this code then writes every kept step from the stored samples into the packed rows, the same steps the write path gives them, and the course says it is not complete until then.
   The newest rows stay: the previous code keeps them, and the check after each start (`subscriptions.check_newest`) brings them up to the stored samples.
   `test_the_roll_forward_after_a_rollback_gives_the_steps_of_the_stored_samples` runs this statement on the case of the review and compares the rows with the stored samples.
   No migration does either reset, because a rollback runs no migration.
   A later change drops the step tables.
6. **Autovacuum by fixed thresholds** as for the step tables, sized for few rows that each sample rewrites: the heap after 1,000 dead rows and analyzed after 1,000 changes, the TOAST table after 5,000 dead chunks.
7. **No writer outside a request waits for a request** (Review 2 of #3046 at b1b14b44).
   A request locks the packed rows of the lengths of a record (token file) in its own order, under the record's (file's) transaction lock of the class `steps.STEP_LOCK`, which it holds to its commit.
   A job that changed the same rows in another order could wait in a circle with it, so every writer outside a request takes that lock first, without waiting.
   The sweep (`steps.prune`) prunes only the records and token files of its batch whose lock it gets and leaves the others to their own request, which prunes them itself, and to its next round.
   Its batch is at most five records and five token files per transaction (`steps.BATCH`), and a pass of the job runs twenty such steps (`jobs.SWEEP_STEPS`), so it holds the locks of a few rows briefly (Review 2 of #3046 at 959f4cd2: one transaction of 100 devices with two token files each took 245.6 ms; figures in F-PR3046).
   The sweep and the expiry of a write cut the older steps off a packed row with array slices from the first element they keep (`steps.CUT_FROM`), not through `hub.course_merge`, whose loop appends element by element (Review 1 of #3046 at 959f4cd2: about 1.4 ms a row of 363 elements, 520 ms for 100 records with all four lengths and three owners in one statement); the result is the same.
   A request of a record that a step of the sweep holds waits for that one step, not for the pass.
   A step of the backfill whose record or token file is held ends its pass and does that step in the next one; the gap job does as before.
   The deletion of an orphaned registration tries the locks of every record it changes first and leaves the registration to the job's next pass when one is held; the user's own withdrawal waits for them in the order of the records, as a request does.

Rejected:

- Blocks of a fixed number of steps per row (32, 64, 128): more buffers and a slower read with six at once than the whole window, and a second key column for every writer.
- A covering index of the step rows clustered per subscription (`CLUSTER`): the order decays with every sample, and keeping it needs a rewrite of the table under a lock.
- Prewarming the step tables after a restart: ADR-2721 rejected `pg_prewarm`, and the rehearsal reaches only what its 10 seconds cover.

## Consequences

- A sample rewrites the packed rows of the lengths it changes, with their TOAST chunks: more bytes per write than a row per step, fewer rows and index entries in all (5 MB against 72 MB for 200 subscriptions over 90 days).
- The old step tables stay empty until a later change drops them.
- The counts of the backfill, the gap job and the prune name packed rows, not steps.
- The figures before and after this change are in [F-PR3046](../hub-call-inventory/F-PR3046.md).
