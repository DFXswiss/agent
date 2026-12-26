# ADR-108: Task dashboard – every task the user reads, across organizations and workgroups, filtered, counted and sorted

Status: Accepted (2026-11-26)
Changed 2026-12-04 (HOME-TOTALS, rule E-58 of the owner: a business figure is computed once, by the hub): the counters over several organizations come from `GET /v1/me/tasks/counts`, which the hub counts over every organization of the user but the ones the client does not list (`exclude_org`, repeated);
the web client and the agent tool no longer add up one answer per organization (sections 3 and 4, the Summary); the rejected alternative of one hub route over all organizations now covers only the task lists.
Changed 2026-12-11 (MY-TASKS, rule E-58 and the owner's order "My tasks"): "only mine" - the owner alone, filtered in the client over the loaded pages and therefore incomplete in a large workgroup - became "My tasks":
the tasks the reader created or is assigned to, filtered and counted by the hub (`mine=1` of the task list and of both counter routes, the reader resolved from the signed request), chosen with one switch "All tasks | My tasks" that puts the counters per status and the order into view and is kept in the address (`?mine=1`);
the agent tool's `--mine` is the same hub filter (sections 1, 3 and 4, the Summary).
Amended by [ADR-796](796-calm-pages.md) (calm pages, rule E-70): section 3 – `/o/:org/tasks` is the landing page of the tasks (the summary and the ten newest tasks), the dashboard of this ADR is its full list `/o/:org/tasks/all`, and its counters and filters stand in the one filter bar of that sub-page, behind "More filters":
"My tasks" is the first filter there (`?mine=1`), and the counters per status that count under it are the ones beside it, never a second row ([06-web.md](../spec/06-web.md) section 5.1a).
Extended by [ADR-906](906-work-management.md) (planned): the board of this ADR stays its own view beside the new status board and its mode of the view switch gets a label of its own, the Home link "Dashboard of all tasks" takes the overview's name, and the overview gains a query beside its filters, saved filters and bulk edit;
the package that changes a statement of this ADR names it in its own pull request.
Amended 2026-12-23 (#2196, [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md), inventory [V67](../hub-call-inventory/V67.md)): section 1b - the hub keeps the counts of the counters as tasks change, and a counter request without a person, topic or query filter reads them instead of every task of its workgroups; the first of three parts.

- [KONZEPT](../KONZEPT.md): [E-41](../KONZEPT.md#e-41) (delivered with it, no rule of its own), [E-04](../KONZEPT.md#e-04), [E-21](../KONZEPT.md#e-21), [E-25](../KONZEPT.md#e-25), [E-26](../KONZEPT.md#e-26)
- Deviates from DESIGN.md: no
- Summary: Task dashboard: the task overview loads every task the user reads in every organization and workgroup and presents captured and agent tasks in the list, table or board mode of one view switch, with counters for the hub's situations, status and urgency from `GET /v1/orgs/{org}/tasks/counts` for one organization and `GET /v1/me/tasks/counts` for several;
  the board's columns are the hub's three `overview` groups plus "closed"; filters cover organization, workgroup, state, situation, status, urgency, person, topic, GitHub organisation, repository, "My tasks" (the tasks the reader created or is assigned to, by the hub) and title, with the order "most urgent first" (`order=urgency`); one click from the menu and Home;
  `agent-platform task overview` and `task list` expose the same task data

A direct order of the client, delivered together with the captured tasks of [E-41](../KONZEPT.md#e-41)
([ADR-107](107-captured-tasks.md)) and without a rule of its own in the concept: "ganz wichtig, wir brauchen ein
dashboard für alle tasks! wo man filtern kann nach Zuständig, prio, status und co".
Under
[E-04](../KONZEPT.md#e-04)/[E-26](../KONZEPT.md#e-26) (the agent tool can do the same) and [E-25](../KONZEPT.md#e-25)
(exactly what was ordered).
Built from the task overview of an organization ([E-21](../KONZEPT.md#e-21), KOR-32), the
agent tool's `task overview` and the situation view per organization (KOR-39), and the ticket fields of
[ADR-107](107-captured-tasks.md) – not beside them.

## Context
- The task overview (`/o/:org/tasks`) lists the tasks of the readable workgroups of **one** organization; the agent
  tool's `task overview` lists working tasks of one organization; the situation view groups one organization's tasks
  by attention.
  A person in several organizations has no single list.
- ADR-107 gave every task status, urgency, person and topic (hub columns, codes and IDs) and the sealed GitHub
  organisation and repository; the lists filter by them.
  "Prio" is that urgency – no second field.
- There are no numbers per status or urgency: the lists are paged (ADR-086), so the client cannot count what it has
  not loaded.
- The hub lists tasks per workgroup only (`GET /v1/workgroups/{wg}/tasks`, right `wg:read`); the readable workgroups
  come from the verified membership log, and a workgroup the user cannot read is never requested.

## Decision

### 1. Counters: `GET /v1/orgs/{org}/tasks/counts`
Right `org:member`, audit read `read.org.tasks.counts`.
The answer is `{by_status: {todo, inProgress, completed},
by_urgency: {low, normal, high, urgent}, total}` over the tasks of the workgroups of the organization the user can
read (the same rule as the situation view, `attention.read.readable_workgroups`; `wg` limits it to one readable
workgroup, an unreadable one is `404`).
The hub filters of the lists apply: `state`, `status`, `urgency`, `assignee`,
`topic` (ADR-107 §5).
**Facets:** the counters per status ignore the `status` filter and the counters per urgency the
`urgency` filter, `total` applies both – so every counter says how many rows a click on it gives, also while another
status or urgency is chosen.
The sealed filters (title search, GitHub organisation and repository) never
reach the hub and narrow only the list.
"My tasks" (`mine=1`: the caller created the task or is assigned to it, also
through an agent account of the caller; contracts/changes/MY-TASKS.md) is a hub filter like the others: the counters
count exactly the listed set, and their facets hold under it.
One `GROUP BY status, urgency` over the indexed columns of ADR-107; the
answer carries codes and numbers only.

### 1b. Kept counts (amendment of 2026-12-23)

**Why:** The counters read every task of the counted workgroups with its attention record on each request: a hash join and a grouping that grow with the workgroup (inventory [V67](../hub-call-inventory/V67.md)).
At 100,000 tasks single requests passed 100 ms ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)), however fast the median was.
The hub therefore keeps the counts as tasks change, outside the request path, and a request reads them.

**What is kept:** Per workgroup, the number of tasks per key `(state, status, urgency, category, reason)`: the task's state, status and urgency, and the category and reason of its attention record (empty for a task without one yet) - `hub.task_count`.
Beside it, per workgroup, the closed tasks (`done/closed`) per key and per quarter hour of UTC in which their record entered `done/closed` (`since`) - `hub.task_count_closed`.
Every figure of the answer is a sum over these rows, with the facets of section 1 applied in the same way as before (`agent_hub.tasks.read.count_tasks` aggregates the kept rows with the loop it aggregated the grouped rows with):
`by_status`, `by_urgency`, `by_overview`, `by_situation`, `by_work_state` and `total` from `hub.task_count`, `done_today` from the quarter hours of `hub.task_count_closed` at or after the start of the reader's day.
The start of a day in every time zone of today lies on a quarter hour of UTC; a request whose day starts elsewhere is answered by the present read (below).
The filters `state`, `status`, `urgency`, `overview`, `situation` and `work_state` and the parameter `tz` are parts of the key or of the quarter hours, so a request with them is answered from the kept counts too.

**What is not kept, and what it does instead:** A request with `query` or `group`, and one with two of `assignee`, `topic` and `mine=1` at once, is answered by the present read of section 1 (the statement of [V67](../hub-call-inventory/V67.md)), unchanged.
A request with `people=1` and one of `assignee`, `topic` and `mine=1` reads its counters from the kept counts of that one selection, and only its `people` by the present read of `agent_hub.tasks.people` (Review 1 of #2239, L1).
That read stays a violation at 100,000 tasks and is not hidden: the inventory names its cells.
The second part (#2239, below) keeps the counts per person and per topic and answers `assignee`, `topic`, `mine=1` and `people=1` from them, each alone.
The third part decides the trees of the query language ([ADR-906](906-work-management.md) section 6, also the ranges over number, creation and last activity of WM-25a): a tree cannot be kept, so its count becomes an indexed bounded read whose answer says truthfully when it stopped at its bound, in a new field of the contract.
Decided on 2026-12-23 as proposed, to be designed in a pull request of its own later: the web client then says in words that a count stopped at its bound and never shows the partial number as the whole.

**How the counts are kept:** Not in the writing transaction: every writer of an attention record takes the global audit lock before the record (`agent_hub.attention.store`), while a writer of a task locks the task row first and the audit lock later (`agent_hub.sessions.taskstate`).
A counter row written by both halves of a task's key would either count a key from two snapshots that never existed together, or need a lock that both halves take and so a new cycle with the audit lock.
And one counter row per workgroup and key, written by every writer, is a hot row: concurrent writers of one workgroup would queue on it.
Instead:

1. **Mark:** A writer only stamps its own row: the triggers `task_zcount_mark` on `hub.task` (an insert, or an update that changes `state`, `status` or `urgency`) and `task_attention_count_mark` on `hub.task_attention` (an insert, or an update that changes `category`, `reason` or `since`) set the column `count_xid` of the written row to the writing transaction.
   The mark is `pg_current_xact_id()`, set before the row is written.
   They compare the old and the new row, not the columns an update names, and the task's trigger is named to run after every other BEFORE trigger, which may change the status (`task_status`, `task_workflow_status`).
   No other row is read or locked, so the lock order of every writer stays as it is, also of the previous hub code during a rollout, of migrations, of the job `workitems.follow`, of the automation rules, of imports and of every writer this ADR does not know of: the mark is the database's, not the writer's.
   The only other writer, a delete of an attention record (only migrations delete one, rule E-66), marks the task row in `task_attention_count_unmark`.
   A restore (`agent_hub.restoring`) writes the rows as exported, marks included; a mark of the source database may lie above every transaction of the restored one, so a mark counts only below the reading snapshot's `xmax`, and the backfill counts every restored workgroup anyway.
2. **Fold:** The job `tasks.counts` (`agent_hub.tasks.kept`), one pass at a time under its advisory lock, is the only writer of the kept counts, so no counter row is hot.
   A round of the job starts with the snapshot's oldest running transaction (`pg_snapshot_xmin`, the round's `xmin`): every transaction below it has ended.
   In steps of at most `FOLD_BATCH` tasks in the order of their IDs, it reads the tasks whose row or record carries a mark at or above the watermark, derives each one's key as it is now, compares it with the key it last counted for the task (`hub.task_count_key`) and adds the difference to the counts; at the end of the round the watermark becomes the round's `xmin`.
   A task changed by a transaction the round's snapshot did not see carries a mark at or above that `xmin`, so the next round takes it; a task taken twice changes nothing the second time.
   A round is a finite set (#2239): its first step fixes its upper mark (`round_xmax`, the first transaction its snapshot does not know), and every step of the round takes only the marks below it.
   The round walks the marks in the order of the task IDs, and new tasks get ever higher IDs: without the upper mark a round took the tasks created after each of its steps too and never ended while more than one step's worth kept coming, so the watermark never moved and the marks since it outgrew `READ_PENDING_MAX` (0 rounds in 60 steps in the test with five new tasks per step of four).
   A mark at or above the upper mark lies at or above the round's `xmin`, so the next round takes it; a stored upper mark below the round's `xmin` (a round the previous release's job started, which does not know the column) is replaced by a new one.
3. **Read:** A request reads the kept counts of its workgroups, and the tasks marked at or above the watermark (at most `READ_PENDING_MAX`; within a second of their write, the job's interval, there are few), with the key each has now and the key last counted for it, and corrects the counts by their difference.
   So the answer is the count of the request's own snapshot, exactly as the present read counts it, not the count of the job's last round.
   The request reads the marks of its own workgroups only (`MARKED_IN_SQL`, indexes `task_count_wg_xid` and `task_attention_count_wg_xid` of migration `20261224093005_task_counts_wg_xid_index`), each table's cut at `READ_PENDING_MAX + 1` before the two are de-duplicated (Review 2 of #2239 at 3168418, finding 1).
   Before, it read every mark of the database and only then kept its workgroups and applied the bound: a backlog of another tenant's writes was read by every request (3,010 rows of the marks for ten marks of the reader's workgroup in the test).
   The second key of both indexes is the expression `count_xid + 0`, which only this read names: on the plain column the planner took the job's index of every mark in a generic plan of the prepared statement and for the state route, whose watermark is a column of the job's row, and read the other workgroups' marks again (`tr-a1e39de9616d`).
   A task never changes its workgroup and its attention record carries the task's, so a mark is found by the workgroup it counts in; the state route's `marked` reads the same way, and the job's fold still reads every mark.
   With more marked tasks than `READ_PENDING_MAX` (the job stalls, or a transaction holds the oldest snapshot back) the request takes the present read within `PRESENT_MAX` tasks and answers `counting` above (point 4), and the log says so (`tasks.counts_pending`).
4. **No present read over the budget** (Review 2 of #2239 at b4948d6, finding 1): the present read of a request the kept counts would answer runs only while the counted workgroups hold at most `PRESENT_MAX` (5,000) tasks; it took up to 185.1 ms over 100,000 tasks (V67), against the rule that every request answers within 100 ms and longer work leaves the request path.
   Over that the request answers `{counting: {reason}}` without a figure (`kept.counting`): `building` while a counted workgroup's counts or its people counts are built or start again, `marked` while more tasks are marked than `READ_PENDING_MAX`.
   Which tasks it holds is a bounded count (`LIMIT PRESENT_MAX + 1`, at most 0.7 ms at 100,000 tasks, V67); the state comes from the kept tables, and the job's progress stays on `GET .../tasks/counts/status`.
   The web client shows that the tasks are being counted and asks again after `COUNTING_RETRY_MS`, never a figure of an earlier read; a hidden tab asks nothing and asks once when shown again (Review 2 at 3168418, finding 4); the tool passes the state on, also `task search` as its `count` (finding 3).
   A request with a grouping never answers `counting`, also not for its `people=1`: its counters and groups read every task anyway, and its `people` are read beside them (finding 2).
   Part 1 (#2196) answered these states with the present read; the reviewer's decision was one contract for both parts, so the counters of part 1 answer by the same rule.
   A request with `query`, `group` or two selections keeps the present read (below): the kept counts never answer it, so there is no state of theirs to report, and it stays the violation V67 names.

**Backfill and repair:** Each workgroup has its row in `hub.task_count_wg`: `building` or `ready`, its `generation`, the cursor of its backfill and the times of its last check.
The migration enters every existing workgroup as `building`; the job enters a new workgroup itself.
A new generation of a workgroup (the migration, a restart, a drift) first sets its kept rows to zero in steps of at most `ZERO_PAGE` rows over its four tables, along their primary keys from the cursor `zero_cursor`.
(Review 1 of #2239, C1: one step that set them all to zero took about 440 ms for the 43,463 + 68,570 rows per dimension of 100,000 tasks; a step of 2,000 rows at most 16.5 ms, V67.)
The step that ends it takes the backfill's `since_xmin`, and a step that set rows to zero counts no task.
A step of the backfill counts at most `BUILD_STEP` tasks of one building workgroup after the cursor.
Then its catch-up folds the tasks of the workgroup marked since the backfill began (its `since_xmin`) in steps of at most `FOLD_BATCH`, in rounds like the fold's (`catch_xmin`, `catch_cursor`; Review 2 of #2239, finding 2).
A round that takes several steps hands the marks since its start to the next round, and the workgroup becomes `ready` only with a step that finds every mark of its round at once.
A round is a finite set (Review 2 of #2239 at b4948d6, finding 2): its first step fixes its upper mark (`catch_xmax`, the first transaction its snapshot does not know), and every step of the round takes only the marks below it.
The round walks the marks in the order of the task IDs, and new tasks get ever higher IDs: without the upper mark a round took the tasks created after each of its steps too and never ended while more than one step's worth kept coming, so it counted no round and gave no other building workgroup its turn.
A task marked at or above the upper mark during the round carries a mark at or above the round's `catch_xmin`, so the next round takes it and no mark is lost.
The backfill's last step did that before in one transaction, unbounded (20,000 marks took 597.4 ms in one step at 100,000 tasks, inventory V67).
Until then no request of the workgroup reads its kept counts: it takes the present read within `PRESENT_MAX` tasks and answers `counting` above (point 4), so no request ever reads a half-built count.
The catch-up ends once the tasks the workgroup's writes mark during one round fit one step; writes that mark more in every round keep it `building`, and it ends with the first round after they ease.
Making it `ready` earlier and leaving the rest to the fold would be wrong: the watermark has passed marks of the workgroup that the fold skipped while the workgroup was `building`.
That state is exposed, not hidden: each round that ends without `ready` is counted in `catch_rounds` (the state route) and logged (`tasks.counts catch_up`).
The backfill takes the building workgroup with the fewest such rounds first, then the lowest ID (Review 2 of #2239 at 609154f, finding 2), so a busy workgroup gives the next one its turn after each of its rounds and holds no other up.
A step of the job is one transaction with one kind of work (finding 3): a fold step or a backfill step.
Which one follows from the job's row (`hub.task_count_job.fold_run`, Review 2 of #2239 at 7204770, finding 1), not from the pass that runs the step.
`fold_run` counts the fold steps since the backfill's last turn, and a fold step that ends its round sets it to `FOLD_TURN` (4).
At `FOLD_TURN` the step is the backfill's turn: a backfill step when a workgroup is building, otherwise a fold step; below it the step folds, and counts when nothing is marked since the watermark.
What is guaranteed while a workgroup is building: the step after a round of the fold ended is a backfill step, and at most `FOLD_TURN` fold steps come between two backfill steps - across the passes of the job, a restart of the hub and any length of a round.
So the fold never holds a backfill up: marks written between steps and a watermark a long transaction holds back delay the next backfill step by at most `FOLD_TURN` steps.
The fold, while it has work, makes at least every other step, and four of five while its rounds go on; a round that ends gives the backfill its turn at once.
Whether a catch-up then ends is up to the workgroup's own writes (above): while a long transaction holds the oldest snapshot back, every round takes the workgroup's marks since that snapshot again, so a workgroup with more than `FOLD_BATCH` of them stays `building` until the transaction ends, counted in `catch_rounds`.
The step counter of a pass of 609154f and 7204770 did not survive the pass: a round that ended with the last step of a pass was folded again from the start of the next one, and a backfill could wait for good.
A step that fails is rolled back whole; the job counts the failed steps in a row and the error's class in its row, waits longer after each (`BACKOFF_SECONDS`, up to a minute) and says so in its status, and the next step that does not fail sets the count to zero - a crash in the middle of a backfill resumes at the cursor.
A step that fails on a check of the kept tables - a count that would fall below zero, which only a drift leaves - would fail again on every pass, and the drift check would never run after it: the job then starts the counts again (`tasks.counts_negative`, Review 1 of #2239).
The job's own row (`hub.task_count_job`) is entered at its first pass, with the watermark at that snapshot: before it no workgroup is `ready`.
**Drift detection:** Once per `CHECK_INTERVAL` the job counts one ready workgroup fully and compares it, in one snapshot (`REPEATABLE READ`), with what a request reads at that snapshot.
A difference is logged (`tasks.counts_drift`, the workgroup and how many keys differ), counted in the workgroup's row, and starts a new backfill under the next `generation`: the counts are set to zero (in steps, above) and counted again, and requests take the present read, or answer `counting` (point 4 of "Read"), until it is ready.
No row is ever deleted (rule E-66): a count that falls to zero stays a row with zero.
The state of the job and of each workgroup of the organization the reader reads is `GET /v1/orgs/{org}/tasks/counts/status` (03-api.md section 4.6).

**Rollout:** The migration `20261223094944_task_counts_kept` adds the columns, the triggers and the tables in one transaction and enters the workgroups; `20261223094946_task_counts_kept_index` builds the indexes of the marks concurrently (`-- transaction: none`).
The previous hub code writes during the rollout: its writes are marked by the triggers like every other write, and it keeps answering the counters with the present read.
The new code answers from the kept counts only for workgroups that are `ready`, so the order of migration, start and backfill never changes an answer.
A rollback to the previous code leaves the tables unread and the marks unused; the triggers cost a comparison per write.
Since part 2 the previous code keeps only some of the kept counts: what guards the counts per person and topic against it is under part 2 below (the writer).
Transaction numbers compare only within one database cluster, so the job keeps the cluster's system identifier beside the watermark (`pg_control_system()`, Review 2 of #2196).
Kept counts of another cluster - another identifier, or a watermark, a round or a backfill above every transaction of this one - are never read: a request takes the present read within `PRESENT_MAX` tasks and answers `counting` above, and the job starts every workgroup again under its next generation (`tasks.counts_foreign`).
A data-only copy of the tables into another cluster (the volume cache) and a `pg_upgrade` bring another identifier; a point-in-time recovery and a promoted replica keep the cluster and its numbers, with kept counts of the data they recovered; the hub's export carries no kept count.

**Bounds** ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 3): the job holds no lock a request waits for - it reads tasks and records without locks and writes only its own tables.
A step is at most `FOLD_BATCH` tasks (the fold and the catch-up of a backfill), `BUILD_STEP` tasks (the backfill's counting) or `ZERO_PAGE` kept rows (the zeroing of a new generation), one transaction sized to end within 100 ms, which also bounds how long it holds its own row locks; the job runs every second.
A job is no call of ADR-1191 (section 3): a step holds only the job's own rows, which no request writes or locks, so a slower step makes no request wait.
#2239 measured a few single counting steps over 100 ms (up to 114.1 ms) on one core with a writer beside them.
At 100,000 tasks, under writes of 2,900 to 4,500 tasks a second for a minute, steps took up to 219.9 ms: counting steps on a bloated task table, and catch-up steps whose statement pages through every task marked since the backfill began (V67, named there and not hidden).
The figures are in the inventory ([V67](../hub-call-inventory/V67.md) and the entries of #2196).

**Part 2: per person and per topic (#2239, amendment of 2026-12-23):**
The migration `20261223162335_task_counts_by` adds one more family of kept counts, `hub.task_count_by` (per workgroup, dimension, value and the key of part 1) and `hub.task_count_by_closed` (per workgroup, dimension, value, quarter hour and state, status and urgency of the closed tasks).
The dimensions and the value a task counts under in each:

- `assignee`: the task's person (`assignee_id`), `''` for a task without one;
- `topic`: its topic (`topic_id`), `''` for a task without one;
- `owner`: who opened it (`owner_id`);
- `pair`: `<owner>/<assignee>`, only for a task that has a person;
- `subject`: its responsible person as `agent_hub.tasks.people` reads it, `coalesce(assignee_id, owner_id)`, the ID as stored.

`hub.task_count_by_closed` keeps every dimension but `subject`, which `people` needs only for open tasks.
`hub.task_count_key` keeps `owner_id`, `assignee_id` and `topic_id` beside the key, so the fold derives the old value of every dimension from the row it already reads, and `task_zcount_mark` also marks a change of `owner_id`, `assignee_id` or `topic_id`.
Nothing else changes in how the counts are kept: the writers only mark their row, the job is the only writer, a request corrects the counts by the tasks marked since the watermark, the drift check compares every dimension, and nothing is deleted.

What the request reads:

- `assignee=<id>|none` or `topic=<id>|none` alone: the rows of that one value, in place of `hub.task_count`, and its closed tasks from `hub.task_count_by_closed`.
- `mine=1` alone: the tasks whose owner or person is the caller or an agent account of the caller (`agent_hub.tasks.read.MINE_SQL`) - the rows of `owner` in that set, plus those of `assignee` in it, minus those of `pair` with both halves in it, so a task that is both counts once.
  The pairs are the ones the workgroups store, never every pair of two members of the set: a caller with 1,000 agents named about a million of them, and one such read took 20,271.8 ms (Review 2 of #2239 at b4948d6, finding 3).
  A small set in few workgroups reads its rows by member (three ranges of the key per member and workgroup, at most `MINE_PROBES_MAX` 600), a larger one every row of `owner`, `assignee` and `pair` of the workgroups, kept where the set holds them - so the read follows the rows the workgroups keep, not the size of the set.
  The set is read in the same statement as the counts, because an agent gets its user when it is confirmed (`agent_hub.agents.store`), so the IDs stay as stored and are never resolved when counted.
- `people=1` without any of `assignee`, `topic`, `mine=1` and a query: the rows of `subject`, each value read as its person (an agent as its user) in the statement, summed per person with every other filter of the request applied to the key in SQL (`open`, `active` and `by_work_state` as `agent_hub.tasks.people` counts them), corrected by the marked tasks; the order and `PEOPLE_MAX` as before.
- Two of `assignee`, `topic` and `mine=1` at once take the present read (above); `people=1` with one of them reads the counters of that one selection and only `people` by the present read (V67 measures these mixed requests).

Every count per person and per topic is read only over the workgroups the caller reads, the same `wgs` the present read takes ([ADR-906](906-work-management.md) invariant 2): a person's tasks of another workgroup are neither counted nor named.
Part 2 adds no check of rights or scope of its own: the routes take `wgs` as before, from `agent_hub.attention.read.readable_workgroups`, one set-based statement per organization (`READABLE`, with no per-workgroup check of rights), and every read of part 2 restricts its rows with `wg_id = ANY(wgs)` in the same statement that counts them; a person's name comes only from those rows.
The statements of a request do not grow with the workgroups it counts; #2239 measured it for a member who reads 1 of 400 workgroups and one who reads all 400 ([V67](../hub-call-inventory/V67.md)).
The migration starts every workgroup again under its next generation (`building`): its requests take the present read, or answer `counting` over `PRESENT_MAX` tasks, until the job has counted it with the new dimensions.

**The writer (Review 2 of #2239, finding 1):** The previous release's job keeps the counts of part 1 only.
On this schema it would set a workgroup `ready` without its counts per person and topic, and after a rollback its fold moves the watermark past changes of a person or topic it never counts per dimension; the new reader would then trust empty or stale counts, also after an upgrade again.
So this release's job names itself in every transaction that writes the state of the kept counts (`set_config('agent_hub.task_counts', 'by', true)`, `agent_hub.tasks.kept.WRITER_SQL`).
The trigger `task_count_writer` sets `hub.task_count_job.by_stale` when other code inserts the job's or a workgroup's row, moves the fold (`watermark`, `round_xmin`, `round_cursor`) or moves a backfill (`state`, `generation`, `cursor_at`, `cursor_id`, `since_xmin`, `built`).
While it is set, every read of the counts per person and topic and the drift check answer None in the statement that reads them (`_BY_TRUSTED`, in the read's own snapshot), so the present read answers, or `counting` over `PRESENT_MAX` tasks; the next step of this release's job starts every workgroup again under its next generation (`tasks.counts_writer`) and clears it.
The counts of part 1 stay read meanwhile, because the previous release's job can take over this one's state at every commit point and keep them exact (Review 2 of #2239 at 609154f, finding 1).
That takeover is what the handover has to make safe, and it does: the previous job knows no zeroing in steps and no catch-up.
During a zeroing (`since_xmin` NULL) it sets the counts of part 1 to zero itself and counts from the start.
During the counting it goes on from the cursor.
During a catch-up the cursor holds `COUNTED` (1970-01-01 UTC and the zero UUID, older than every task), so it reads a backfill with nothing left to count, folds every mark since `since_xmin` (each against the key it was counted under, so a task the catch-up folded already changes nothing) and sets the workgroup `ready`.
With a NULL cursor there, as at 609154f, it would have counted every task a second time (a replay published 10,000 for 5,000 tasks).
Its write sets `by_stale`, so its counts per person and topic are never read, and this release's job counts every workgroup again.
And per generation (Review 1 of #2239): a workgroup becomes `ready` by this release's job with `by_generation` its generation, and the counts per person and topic are read only where `by_generation` equals `generation`.
A generation the previous release's job set `ready` has none, so its counts per person and topic are never read, also when the mark of that write were lost, and this release's job counts it again under its next generation (`tasks.counts_generation`).
A previous-release job that sets `ready` or moves the watermark satisfies neither condition.
Why a guard, although the release runbook ([platform-release.md](../runbooks/platform-release.md) steps 4 and 6, ADR-758) runs exactly one hub process per database and takes the way back after an applied migration only through the restore point?
The runbook covers a release of its timer, not a hub started by hand, a rollback a person decides after a green step 6, or another runbook.
And [ADR-906](906-work-management.md) invariant 6 holds that the previous release's code writes into the new schema during a rollout and after a rollback.
A `ready` without the counts per person and topic would serve wrong figures without any sign, so the guard is kept, and it costs one comparison per read.
This holds for a rollout with both releases running, a rollback (also in the middle of a backfill's zeroing, counting or catch-up) and an upgrade again; the tests run the previous release's own module (`tests/platform/hub/tasks/kept_previous.py`) against this schema and compare its counts of part 1 with a fresh full count before this release's job repairs anything.
Until this release's job has counted every workgroup again, the requests per person and topic answer `counting` over `PRESENT_MAX` tasks (point 4 of "Read").
Before Review 2 at b4948d6 they took the present read, the violation [V67](../hub-call-inventory/V67.md) named at 100,000 tasks.
At 100,000 tasks the job counted the workgroup again in 202 steps, 7.6 s of steps, and since the zeroing goes in steps (above) in 228 steps, 7.6 to 8.1 s of steps (V67, sections of #2239).
The guard against kept counts of another cluster covers the new tables: they are read only through the watermark of `hub.task_count_job`, a restart starts every workgroup again and the first steps of its backfill set them to zero with the counts of part 1, and no export carries them.
The rebuild of projections neither locks nor digests any of the kept tables (`agent_hub.backup.rebuild.NOT_PROJECTED`): no rebuilder reads or writes them, and a lock would stop the job's steps for the time of a rebuild, and with them every request of a workgroup whose marks pass `READ_PENDING_MAX` meanwhile.
The drift check reads the kept rows of the new tables in pages of its `REPEATABLE READ` transaction, so no statement of it reads every row of a large workgroup at once.
A step writes up to a row of each dimension per task, so part 2 makes the steps smaller: `FOLD_BATCH` 250 tasks instead of 1,000 and the backfill's `BUILD_STEP` 500 instead of 2,000 (the full count of the drift check keeps reading `BUILD_BATCH` per statement); with the steps of part 1 a step took up to 179 ms at 5,000 tasks of 1,000 people.
Bounds: a request with one value reads the rows of that value.
`people=1` reads the `subject` rows of every counted workgroup, one per person, key and workgroup, summed in the statement, so it grows with the workgroups a member reads (at 100,000 tasks of 1,000 people a median of 13.4 ms in one workgroup, 39.4 ms over 400, slowest 72.9 ms); the figures at 5,000 and 100,000 tasks and 1,000 people are in the inventory ([V67](../hub-call-inventory/V67.md)).

### 1a. The start page's situations as a filter
The first design used the three coarse groups **In progress**, **Waiting for a question** and **No agent**.
HOT-53
replaced them with the hub's situations (`answer`, `person`, `merge`, `decision`, `stuck`, `paused`, `pull`, `result`, `todo`,
`working`), which are now the dashboard filter and its first counter group.
The client shares that closed list as
`OVERVIEWS`; it does not derive a second state model.

- The task-list and count routes take both `overview` (the three coarse groups `working`, `waiting`, `no_agent`) and
  `situation` (the ten situations: those of HOT-53 and `pull`, [ADR-387](387-tasks-the-system-books-as-completed.md)).
  The counts answer both `by_overview` and `by_situation`; each facet
  ignores its own selected value while calculating that facet.
- The dashboard filters by `situation` and shows its first counter group from `by_situation`.
  The board instead places
  each loaded row by its attention `overview`.
- A captured task that was never started is represented by the hub's situation and counts there; the client does not
  infer a counter group from task or session state.
- A row frame does not carry the attention record: a list filtered by situation keeps the rows it holds and takes no new
  one from a frame, and loads again when a row of its workgroups appears or changes its state; the counters do the
  same.
- The agent tool also exposes the coarse facet: `--overview working|waiting|no-agent` on `task overview` and `task
  list`; `counts.by_overview`.

### 2. Order "most urgent first"
`GET /v1/workgroups/{wg}/tasks` takes `order=urgency` beside `activity` and `created`: urgency rank descending
(`urgent`, `high`, `normal`, `low`), then latest activity, then task ID, with a cursor of its own
(`{at, id, rank}`, opaque to the client).
Clients merge several workgroups' lists in the same order (the cut-off of
KOR-32 applies to every order).

### 3. Web: the task overview becomes the dashboard
The route stays `/o/:org/tasks` ("Tasks" in the menu, the bottom bar on a phone) and gains a link on Home ("Dashboard of
all tasks"), one click each.
(Amended by [ADR-796](796-calm-pages.md): `/o/:org/tasks` is the landing page of the
tasks, and what this section describes is its full list `/o/:org/tasks/all`,
[06-web.md](../spec/06-web.md) section 5.1a.)
It lists every task of every organization of `GET /v1/me` whose log is verified and every
workgroup there the user can read – captured tasks and agent tasks in one loaded set – with "organization · workgroup" per
row when there are several organizations.
"More filters" of the sub-page's filter bar (amended by
[ADR-796](796-calm-pages.md): the one filter bar of the full list, no card of the page's own) contains the counters of the
hub's situations (§1a), per status and per urgency over exactly the organizations listed (of one its
`…/tasks/counts`, of several
`GET /v1/me/tasks/counts`, counted by the hub over every organization of the user but the ones named in
`exclude_org`: an organization whose log is not verified, or that a saved view did not choose, is neither listed nor
counted; one request names at most 100, so while more are not listed the hub counts the listed workgroups (`wg`, at
most 100), else the counters stay pending without a request; the workgroups a saved view chose
(ADR-455 section 6) are counted by the hub alike: one by its organization's route, several by
`GET /v1/me/tasks/counts?wg=…`, at most 100); a click on one sets that
filter, a second click clears
it.
The same view switch of ADR-455 presents the rows as list, table or board.
"More filters" of the filter bar
contains the counters and the remaining filters; every active filter is a chip of the bar, and its one "Reset" clears
them all.
The board has the four columns waiting, working, no agent and
closed, taken directly from each loaded row's hub attention `overview` (null is closed; a missing record is not
placed), without another request or a client-side state derivation.
In board mode the chosen situation is kept but
not applied: the columns are the four overview groups, and suspending the situation filter lets every column show all
its tasks.
Returning to list or table applies the situation filter again.
Filters:
organization, workgroup, state, situation, status, urgency (Prio), person (Zuständig), topic,
GitHub organisation and repository, "My tasks", title search; they combine.
"My tasks" is the switch "All tasks |
My tasks" beside the workgroup filter: one click asks the hub for the tasks the reader created or is assigned to
(`mine=1`), in every mode; while it is on, the counters per status and the order stand right below it instead of in
the closed card, and the address keeps it (`?mine=1`).
(Amended by [ADR-796](796-calm-pages.md): "My tasks" is the
filter "Whose tasks: My tasks" of the filter bar of the full list, the first one behind "More filters"; the counters
per status that count under it are the status counters there, and the order is the shell's "Sort by".)
Sort: latest activity (default), newest,
most urgent.
The counters load again when a filter changes, when a row of the shown workgroups appears or changes its
state, status, urgency or person (a live row frame), and after a reconnect.
"Capture task" stays (in the route's organization).
Filters stay in the screen's state, not in the URL (a
search text in the address would reach the hub) - but for "My tasks" and the situation, which name no content.
(Amended by [ADR-796](796-calm-pages.md), C4: the filters with closed values or IDs and the order stand in the query
of the address, the search text in its fragment, which a browser never sends.)

### 4. Agent tool: `task overview` and `task list`
`agent-platform task overview` is the same dashboard: every readable workgroup of every organization of the user
(`--org` one organization, `--wg` one workgroup), the filters `--state` (a task state or `open`), `--mine`,
`--search`, `--overview`, `--status`, `--urgency`, `--assignee`, `--topic`, `--github-org`, `--repo`, the order `--order
activity|created|urgency`; the answer has the rows with organization and workgroup, the organizations and workgroups
read, and the `counts` of exactly the organizations read (without `--org` and `--wg` every organization of the user,
the hub's count `GET /v1/me/tasks/counts` without a filter; none counts none).
`task list --org`
without an attention category is the dashboard of that organization;
`task list --wg` takes the same filters, `--order` and `--search`.
`--mine` is "My tasks" of the web: the tasks the user created or is
assigned to, also through an agent account of the user - the hub's filter `mine=1` on every list and on the counters,
never a filter of the tool's own.
The MCP server reaches both through `run`/`search`.

## Consequences
- One loaded task set for every task a person may read, presented as list, table or board; the numbers come from the hub and are right without loading
  every page.
- The hub answers counts per readable workgroup set – codes and numbers it already holds; it learns nothing new.
- A dashboard over many organizations requests one list per readable workgroup and one counter request
  (`GET /v1/me/tasks/counts`; it names the organizations it does not list – not verified, or not chosen by a saved
  view –, at most 100; while more are not listed it names the listed workgroups with `wg` instead, at most 100; only
  when neither fits do the counters stay pending - dashes, no request, no error); the lists stay paged and bounded as
  before (ADR-086).
- Rollout: the hub first (route, order), then web and agent tool; an older hub answers the counter request with `404`
  and the dashboard says that the counts could not be loaded, the list works.

## Specification and evidence
- 03-api.md §4.6 (counts route, order `urgency`, `overview`), 06-web.md §5.1a (dashboard); contracts:
  `api/orgs-tasks-counts.request.json`, `api/orgs-tasks-counts.response.json`, `api/workgroup-tasks.request.json`
  (`order`, `overview`), `audit/read.org.tasks.counts.json`; `agent-parity.md` (`tasks-dashboard`).
- Evidence: hub tests (facets, readable workgroups only, one workgroup, `order=urgency` with paging, the overview
  filter and counters, a captured task's record `done/idle`, every record in exactly one overview); contract tests;
  web unit tests (counters, order, merge, two organizations, click on a counter) and end-to-end tests on desktop and
  phones (two organizations, counters, click to filter, person, organization, order, search); agent tool tests against
  the hub double and the real hub.

## Alternatives considered
- A new screen beside the overview: two lists of the same tasks (the order asks to build it from the existing overview).
- Counting in the client: wrong as soon as a list has a further page.
- One hub route for the task lists over all organizations: the rights, keys and logs are per organization; the client
  already verifies each organization's log and merges the lists.
  This rejection covers only the task lists: since
  HOME-TOTALS the counters over several organizations are one hub route, `GET /v1/me/tasks/counts` (codes and numbers
  only, no sealed content; the organizations the client does not list are left out with `exclude_org`).

## Deviation from DESIGN.md
None beyond ADR-001.
