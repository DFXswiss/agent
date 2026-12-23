# Pull request records in the Agent database

This file is a concept.
Only its tables, closed lists and storage are built (section "Shapes"); the rest is a concept.
Where it says "today", it describes the built state it starts from.

## The order

The owner ordered two things on 2026-12-23.

- Everything the platform knows about a pull request, its reviews included, is kept only in the Agent database and shown only on the pull request page of the platform.
  Nothing of it is posted on GitHub any more.
  A pull request on GitHub carries a link to its page at the very top of its text.
- A review tells two kinds of finding apart: one that makes the pull request itself a step back for the repository, and one that only means the task is not finished.
  Only the first kind holds the merge.
  The second kind becomes an open to-do of the task, and the pull request merges.

The reason for the first part is that the records are for the team, the database answers faster than GitHub, and every comment costs GitHub requests.
The reason for the second part is that reviews hold pull requests today which improve the platform, because they do not also improve something else.

## What holds today

- A review is a comment on GitHub.
  The hub learns of a review by reading that comment and parsing its machine block (`agent_hub.pulls.a38_reviews`), and keeps the result as a row of `hub.core_review` and in the columns `review1_*` and `review2_*` of `hub.core_pull`.
- The review subagent runs under the rights profile `review`, which writes nothing on GitHub, so it answers with the comment's text and its parent session posts it ([coordinator mode](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md)).
- The CI gate starts the light checks when the Review 1 comment of a head arrives on GitHub ([no CI before Review 1](adr/902-no-ci-before-review-1.md)).
- A merge needs Review 1 and a Review 2 that reports zero defects at the merged head ([a merge never waives Review 2](adr/1153-a-merge-never-waives-review-2-or-its-fixes.md)).
  The pull request quality rules of [`docs/a38.md`](../a38.md) say that a finding of a review is fixed in the pull request and not deferred.
- Behind the switch `e93_agent_db_authority`, the hub keeps one stored decision per open pull request of the coordinated core repositories in its own database and recomputes it from that database ([Agent database authority](adr/1869-e93-agent-db-authority-implementation.md)).
  No consumer reads that decision, the Agent API offers it only while `pull_decision_read` is on as well (section "The Agent API"), and it does not judge the conditions of a single merge request, which are judged outside it ([KONZEPT.md, open deviation of E-93](KONZEPT.md#d-offen)).
- The page `/github/:owner/:repo/pull/:number` exists ([web specification](spec/06-web.md), "Deep link of a pull request").
  It shows the tasks that touched the pull request, each with its one row of state, which includes the newest `review.verdict` of that task as "Review passed" or "Review rejected".
  It shows no A38 review comment, no finding and no record of Review 1 or Review 2.
- A task has a state and a title, and it may have sub-tasks: tasks of their own, each with its own assignee and status ([work management](adr/906-work-management.md)).
  A milestone has checklist items ([milestones](adr/1049-milestones.md)).
  A task has no list of what remains to be done.
- Besides reviews, these records are posted as comments today: the local CI report, the visual review, the release record, the coordinator's closing comment, the lists of findings a session posts, notices that a pull request waits or is blocked, and, in repositories that run the guard workflow, the guard's own records.

Measured on the production hub on 2026-12-22 ([GitHub request inventory](github-request-inventory.md), section 0): the sessions of the platform's main workgroup made 28 comment operations in the measured hour; section 6.1 reckons each at about 6 GitHub requests.
The inventory names no clock time for that hour of the session operations; section 6.1 sets them against the requests the devices counted in the hour 11:00 to 12:00 UTC.
In the hour 11:43 to 12:43 UTC the hub received 65 `issue_comment` deliveries across all workgroups.
A delivery for a pull request queues a read of that pull request; pending reads of the same pull request are coalesced.
The queue reads one pull request at most once every 3 seconds and holds at most 10 000 waiting keys; a new key beyond that is refused (`agent_hub.pulls.queue`).
Reconciliation lists open pull requests and tries to queue reads for differences and for stored open pull requests missing from the list; it runs every 60 seconds, every 300 seconds below 1 000 remaining points, and not while paused (`agent_hub.pulls.reader`, `agent_hub.pulls.github_app`).

## Principles

- The record is made where it is kept: the reviewer gives its result to the hub, and the hub stores it.
  No step in between writes to GitHub and none reads it back.
- The hub decides from facts it keeps in clear: head, run, model, counts per class.
  It cannot read the text of a finding and does not need to.
- Texts are sealed like every other content of a workgroup and opened in the browser of a member.
- Nothing is deleted: a record that a newer one replaces stays, marked as replaced.
- No request of the Agent API waits for GitHub.
  What needs GitHub is a job of the hub, and its state is a fact the API serves.
- A local agent and the hosted orchestrator get the same operations.
- Every part is behind a switch of one line, off until it is complete.

## Part one: the records leave GitHub

### The link at the top of the pull request text

Every pull request of a repository the platform coordinates carries as the first line of its text the address of its page, from the moment it exists on GitHub, as a draft too:

```
https://agent.dfx.swiss/github/DFXswiss/agent/pull/2029
```

- The line is the address alone, without a label, so GitHub renders it as a link.
  The host is the public address of the hub that coordinates the repository.
- The number exists only after GitHub created the pull request.
  The component that sends the creation to GitHub, today the runner (`agent_runner.github.pulls`), therefore writes the text a second time, with the line, as part of the same operation; a session never writes the line itself.
- A later change of the text keeps the line: the same component puts it first whatever the session sent.
- A pull request a person opened on GitHub directly gets the line by a job the hub starts when the `opened` delivery arrives.
- A change of the text on GitHub itself gets the line back by a job the hub starts when the `edited` delivery arrives; it writes only when the line is not first.
- The rule for pull request texts ([pull request text sections](adr/702-pull-request-text-sections.md), `CONTRIBUTING.md` "Pull request text") is amended: the line stands before the summary and counts for no limit.
  Both copies of the rule, the device's and the hub's, change together, and their parity test covers the line.
- The cost is one more write per created pull request; the measured hour had 14 creations.

### What a record is

A record is one entry of the platform about one pull request at one head.
Its kind comes from a closed list.

| Kind | Replaces today's | Who gives it |
|---|---|---|
| `review` | Review 1 and Review 2 comments, with or without findings | the reviewing session or subagent |
| `local_ci` | the local CI report | the session that ran the tests |
| `visual_review` | the visual review of screenshot baselines | the reviewing session |
| `release` | the release record of a release pull request | the session that prepared the release |
| `closing` | the coordinator's closing comment | the hub |
| `notice` | waits, blocks, cancelled or hand-started runs, lifecycle | the hub |

A list of findings a session posts today as a comment of its own is no kind: findings exist only inside a review record.

A record has two halves.

- The clear half is a row of the hub: organization, workgroup, repository, number, kind, head, the session and task that gave it, the time, and the facts of its kind.
  For a review these are the run (1 or 2), the count of complete passes, the model of each lane, and the counts of findings per class.
- The sealed half is an event of the workgroup with the text: the summary, each finding with its file and line, the prompt, the evidence.
  The row's ID is the reference of that event, as a milestone's checklist item is kept today ([milestones](adr/1049-milestones.md)).
- Only a record a session gives has a sealed half, because the session authors the event.
  The hub cannot author a sealed event: the author of an event is a user, a device or an agent (`hub.event.author_kind`, migration `0026_agent_own_identity.sql`), and the hub never holds the workgroup key (`agent_hub.mergepolicy.constraints`).
  A record the hub gives (`closing`, `notice`) therefore has only its clear half; its facts are codes, and the page words them from the catalog.
- The sealed half never holds file contents, a patch or a diff ([E-67](KONZEPT.md#e-67)).
  A finding names file and line and says in words what is wrong.
  A prompt is kept without the diff it carried, as the start text of a reduced review does ([`docs/a38.md`](../a38.md), "Reduced review of a later head"), and the record names the commits it was built from.
  The component that seals the record leaves such content out.

### How a review is recorded

- The platform already has the operation `review.verdict`: a session gives a verdict for a repository, a number and a head, with sealed text.
  Its parameters and its result are sealed for the hub today, so the hub knows that a verdict was given and by which session, and nothing of what it says (`agent_hub.mergepolicy.constraints`).
  It is extended by the clear half; no second operation appears.
- The registration of the operation carries the clear facts beside the sealed parameters, as the registration of a review comment carries its facts (review, run, head, defects, `blocks_merge`, posted and, for Review 2, `model`) today ([one review comment per head](adr/1145-one-review-comment-per-head.md)).
  Unlike that registration, which names the pull request only as a sealed link tag, it names repository and number in clear.
- The core repositories come first, because the hub already keeps repository and number in clear for every linked pull request of a core repository (`hub.core_pull_task`).
  For a pull request outside them the hub does not keep repository and number in clear today: they stay on the device (`agent_hub.tasks.completion`), and the registration of a review comment names the pull request only as a sealed link tag ([one review comment per head](adr/1145-one-review-comment-per-head.md)).
  Recording such a pull request therefore needs the hub to keep repository and number in clear for every pull request a task creates or pushes to through the platform, from the registrations of `github.create_pull_request` and `github.push`; this concept names that change of the rule, and it is the last step of the work.
  Until that step the review of a pull request outside the core repositories stays a comment.
- `github.push` names a branch, not a number.
  The device maps the pushed branch to the open pull request that the operations of the same task name with that branch, as it resolves the pull request of a push for its registration today (`agent_runner.contexts.involvement`), and names that number in the registration.
  A push to a branch without an open pull request fills no row.
- A pull request outside the core repositories without such a registration, one a person opened on GitHub or one created before the switch, has no row.
  Its review record is refused with its reason, and its review stays a comment, until a session of a task pushes to it through the platform, which fills the row.
- The hub checks the clear facts: the head is the head it keeps for the pull request, the session may review this pull request, and no other review record of the same run exists for the head.
  For a pull request outside the core repositories, from the last step on, the head checked is the head of its row in `hub.pull_record_pull`, and the right to review follows from the task of that row and the task of the session.
- In the transaction that accepts the registration the hub writes the record row, one row per finding and, for a core repository, the row of `hub.core_review` and the review columns of `hub.core_pull`.
  The rows are those the reader writes today from a parsed comment, with the record as their source instead of a comment ID.
  Everything that reads them today, the merge assessment, the plan of the pull request flow, the coordinator and the Pull Requests page, reads the same columns and does not change.
- The rights profile `review` may give this operation.
  The reviewing subagent records its own result, and the step in which its parent copies the text into a comment ends.
- The question "is there a Review 1 at the newest commit" is the read of one row of `hub.core_pull` by its key: `review1_on_head`.

How the first step decides the details (`agent_hub.operations.review_records`, check H3f of the registration):

- The session names its review's facts in the optional parameter `record` of `review.verdict`; its runner names them in clear as `review_record` beside the sealed parameters, only toward a hub that takes them, and a hub before it gets the registration it always got.
- "The session may review this pull request" means: the session's task has a link of it in `hub.core_pull_task`, in any role, as the hub ties every task that worked on, read or reviewed it.
  The repository must be a listed, coordinated core repository of the task's organization; otherwise the review stays a comment (`not_core`).
- Every refusal is `rejected` with `params_invalid` and names its reason: besides the reasons of the section "Shapes", `review_facts`, `finding`, `not_core`, `not_kept` (the hub keeps no row of the pull request), `stale_head`, `not_reviewer`, and `replayed` for a repetition whose facts would pass now.
  The form allows 100 findings, so the hub refuses more than 50 with its own reason instead of a malformed registration.
- While the comment decides (`records_decide` off) the record writes no row of `hub.core_review` and no review column of `hub.core_pull`: beside the comment's row it would count the review twice.
  With `records_decide` it writes them, with the record as their source, by the reader's rules.
- The parsed comment and the record of the same head and run are compared where the second of the two arrives: in the registration when the reader already keeps the comment, in the reader when the comment is new to the hub.
  The comment agrees when it is valid, its defects are the record's merge blockers and to-dos (a hint is no defect), and the model of a Review 2 comment is the model of every lane.
  The two counters `record_agreed` and `record_differed` of `hub.core_pull` hold the result; the Agent API serves them as `counts.agreement`.
- The to-do a finding finds not done (`reopens`) is carried in the registration but not stored by this step: opening and reopening to-dos from findings is the step of the switch `task_todos`, which passes them to `agent_hub.records.store.insert_record` at the place `agent_hub.operations.review_records.record` names.

### What follows a record instead of a comment

- The light checks of a head start when the hub stored the Review 1 record of that head: the hub's flow plans the dispatch as it plans every other step ([hub orchestration](adr/1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md)), and the workflow that listens for the comment ends.
  The rule itself does not change: no check with a runner before Review 1 of the current head.
- The stored decision of the pull request is recomputed by the job that recomputes it today, queued in the same transaction.
- The sessions of the pull request are told through the events they already read.
- The claim that reserves the one review comment of a head becomes the uniqueness of the record row.

### What stays on GitHub

- The code, the title and the text with the link, and the checks of GitHub Actions.
- What people write there by hand; the hub keeps reading it, and no rule depends on a comment.
- Records posted before the change stay where they are; the hub has parsed them already and keeps their rows.
- Until the last step of the work, the review comments of pull requests outside the core repositories (section "How a review is recorded").

### Who sees a record

- Records are visible to members only (decided by the owner on 2026-12-23).
- This holds for public repositories too: a visitor without an account sees on GitHub the code, the title and the text with the link, and the page behind the link asks for a sign-in.
- Until the last step of the work, the review of a pull request outside the core repositories is still a comment on GitHub, in a public repository visible to everyone; `KONZEPT.md` keeps this as an open deviation.

### Who can merge on GitHub

- The hub writes no commit status for its decision: GitHub does not learn whether a pull request may merge.
- Write access to the coordinated repositories is held by admins only.
  Every employee works and merges through the platform, where the stored decision binds.
- An admin can merge on GitHub by hand; that is intended and is no gap of this concept.
  The hub learns of such a merge through its delivery, as of every other.

### Repositories that run a guard workflow

Two of the coordinated repositories run a review bot of their own as a workflow, and the guard workflow reads review comments where it is installed.
A repository leaves comments only when the hub decides Ready, CI and merge for it; until then it keeps its comments, and the hub stores the record in addition.
The switch is per repository for this reason.

## Part two: merge blockers and task to-dos

### Three classes of finding

Every finding of a review has exactly one class.

| Class | The question it answers with yes | Effect |
|---|---|---|
| `merge_blocker` | Is the target branch worse after this merge than before it, in something that works or holds today? | The pull request does not merge. |
| `task_todo` | Is the task not finished with this pull request, although the merge is a step forward? | The pull request merges; the task stays open. |
| `hint` | Neither. | None. |

A merge blocker names what gets worse, from a closed list.
The hub refuses a merge blocker without it, so the class cannot be chosen without saying why.

| Harm | Meaning |
|---|---|
| `build` | The build, the tests or the checks of the target branch fail after the merge. |
| `regression` | Something that works today no longer works, for a user or for another part of the system. |
| `security` | An access, a secret, a boundary of trust or of encryption is weakened. |
| `data` | Stored data is lost, corrupted or changed in a way that cannot be taken back. |
| `money` | A booking, a balance, a price or a payout becomes wrong. |
| `rule` | Running code breaks a binding rule of the platform, such as the limit of 100 ms for every call. |
| `false_rule` | A binding document of the repository states something false that others act on. |

What is a task to-do and no merge blocker:

- The pull request does part of the task and the rest is missing.
- New code has a defect and is not reachable, because its switch is off.
  The switch stays off while the to-do is open.
- A test for new code is missing while the checks of the repository are green.
- A document the pull request adds is incomplete or inexact, and no one acts wrongly on it.
- A measurement, a list or a piece of evidence a rule asks for is missing.

What is neither:

- A wrong or inexact sentence in the pull request text: the text is corrected on the spot, costs no commit, and is no finding.
- Wording, a stricter test than the rules ask, comfort.
- A defect that existed before the pull request and that it neither touches nor worsens.
  The review reports it once; it becomes a task of its own in the backlog, linked to this one, and not a to-do of this task, because the task would otherwise never end.

Where a reviewer cannot decide between merge blocker and to-do, the harms `security`, `data` and `money` decide for the merge blocker and every other case for the to-do.

### The to-do list of a task

A task gets a list of to-dos.
The list is what "done" means for the task: a task with an open to-do is not finished.

A to-do is neither a sub-task nor a checklist item.
A sub-task ([work management](adr/906-work-management.md)) is a task with its own assignee, status, sessions and place on the board; a to-do has none of these, is done by a pull request of the same task, and is written by a review from a finding.
A checklist item ([milestones](adr/1049-milestones.md)) belongs to a milestone, not to a task.

- A to-do is a row of the hub with the task, its position, its origin, its state and, where it came from a review, the record, the finding and the pull request of origin.
  Its text is a sealed event of the workgroup, like the text of a record.
- Origins: `order` (written when the task was ordered or planned), `review` (a finding of the class `task_todo`), `person`, `session`.
- States: `open`, `done`, `dropped`.
  `done` names the pull request and head that did it; `dropped` is given only by a person and names that person.
  A row is never deleted.
- The task row keeps the count of open to-dos, changed in the same transaction as the to-do, so no read counts.
- A task without a pull request has the same list: the list belongs to the task, not to the pull request.

Operations, the same for a session, a local agent and the hosted orchestrator, and the same actions in the web client:

| Operation | Does | Who may |
|---|---|---|
| `task.todo_list` | returns the to-dos of a task | every session of the task and every review of one of its pull requests |
| `task.todo_add` | adds one to-do | the same, and a person with write rights |
| `task.todo_done` | marks one done, with pull request and head | a session of the task, and a person |
| `task.todo_drop` | drops one | a person only |

A review does not call `task.todo_add` for its findings: the hub writes the to-dos of a review record itself, in the transaction that stores the record, for the task responsible for the pull request (`hub.core_pull_task`, or, outside the core repositories, the task of its row in `hub.pull_record_pull`).
The reviewer cannot forget it, and the finding and the to-do cannot differ.

### How the to-do list is built

The details this concept left open, decided in its sense when the list was built (switch `task_todos`):

- A session's to-do takes the ID of its `task.todo_add`, so its text is the sealed parameters of that operation; a person's to-do takes the ID the client sealed its text under, the event `task.todo` of the task's workgroup, stored before the to-do itself.
- A session acts on the list of its own task; a review runs as a subagent of the task whose pull request it reviews, so "every review of one of its pull requests" is a session of that task.
- `task.todo_add` is in the class `ask`, so a review session, whose profile does not write, may add one; `task.todo_list` is `read`, `task.todo_done` and `task.todo_drop` are `write`.
- The hub denies `task.todo_drop` to every session (`rights_denied`); a person drops a to-do in the web, with `agent-platform todo drop`, or through the hosted orchestrator, which runs that command for its person.
- `done` names a pull request of a listed core repository of the organization by `owner/name`, number and head; another repository is not found, because the table names core repositories only until the last step of the work.
- Answers name a repository by `owner/name`, never by its row ID.
- A refused session operation answers its reason with an existing operation error: `not_found`, `limit_exceeded` for 200 open to-dos, and `params_invalid` for a to-do that is not open (`todo_state`) or an ID that is taken (`todo_exists`).
- A repeated registration writes nothing and answers the to-do as it stands.
- `task.complete` carries an empty clear field to a hub that knows the second condition, which answers the refusal with the count of open to-dos; a device that does not know it is not asked.
  The hub's own booking holds the task all the same: at the end of the turn, in the report of an outcome (`waiting` `todos_open`) and in the job `contexts.pulls_done`, which takes no task with an open to-do as a candidate.
- Each of these reads the kept count of the task row, never the rows of the list.
- No migration: the tables, the kept count and their checks exist.
- The to-dos a pull request left are listed in the agent tool without their texts, since they belong to tasks of several workgroups; the list of a task opens them.

### What a review does with the list

- It reads the list first.
  What stands there as open is known and is not reported again; this is the list of what was already decided, kept by the platform instead of copied into each prompt.
- It checks every to-do the pull request claims as done.
  One that is not done is a finding of the class `task_todo`, and the hub opens the to-do again.
- It checks the pull request against the task: what the task asks and the pull request does not do is a to-do, not a merge blocker.
- It reports a merge blocker only with its harm.

### The rules that change

- Merge: Review 1 and Review 2 exist at the head, and neither has an open merge blocker; the other conditions (checks, conflicts, approvals) stay as they are.
  The count of to-dos is no condition.
  This replaces "Review 2 reports zero defects" in [a merge never waives Review 2](adr/1153-a-merge-never-waives-review-2-or-its-fixes.md) and the field `blocks_merge` of the review's machine block, which becomes the count of merge blockers.
- Ready: the same holds for Ready.
  The condition "a clean Review 2 comment" of [no Ready before Review 1 and Review 2](adr/1298-no-ready-before-review-1-and-review-2.md) becomes a Review 2 record without an open merge blocker at the head, and its refusal `review2_defects` counts merge blockers only.
- Done: a task is finished when none of its pull requests is open and its list has no open to-do.
  Both bookings of a finished task get this second condition: the `task.complete` a session requests, and the booking the hub makes by itself once the task's pull requests are merged or closed (`agent_hub.tasks.completion`, job `contexts.pulls_done`).
- Self-contained pull requests: the quality rule of [`docs/a38.md`](../a38.md) that a finding is fixed in the pull request holds for merge blockers.
  A to-do is fixed in a later pull request of the same task.
- Complete tests: a missing test stays a finding and is a to-do, never a merge blocker of its own (decided by the owner on 2026-12-23).
  Where a check of the repository measures the coverage and fails, the failed check holds the merge like every other failed check.
  This replaces the sentence of the quality rules of [`docs/a38.md`](../a38.md) that complete tests are never deferred.
- Defects from before: reported as today, and filed as a task of their own instead of counted against the pull request.
- Review 1 runs until it finds no merge blocker, then records; its to-dos go with the record.
  The limit of five complete passes stays.
- `REVIEW.md` and the prompts of the review jobs name the three classes, the harms and the reading of the list.

### Releases

- Open to-dos never hold a release (decided by the owner on 2026-12-23).
- A release into production is the decision of an admin, taken on the admin's own responsibility.
  The rules of the platform do not bind an admin in it; the page of a release pull request shows the count of open to-dos of the tasks it contains, as information.
- That count is a kept column of the release pull request's row.
  A job changes it, queued in the transaction that changes the count of open to-dos of a contained task or the contents of the release.

### After the merge

- The task stays open with its to-dos, and its session goes on with them: it opens the next pull request of the same task.
- The page of the merged pull request shows the to-dos it left, with their state.
- A to-do with a switch: the switch is turned on by its own pull request only when the to-dos that name it are done.

## Data model

Clear columns only; every text is a sealed event.

| Table | One row is | Key and indexes |
|---|---|---|
| `hub.pull_record` | one record | ID; the unique index and the two indexes below |
| `hub.pull_finding` | one finding of a review record | record and position; class, harm, the to-do it opened |
| `hub.task_todo_item` | one to-do | ID; index on task and position; the two indexes of origin below |
| `hub.core_review` | one review, as today | gets the record as a second possible source |
| `hub.core_pull` | one pull request, as today | gets the counts below |
| `hub.core_pull_decision` | one decision, as today | read by its key |
| `hub.pull_record_pull` | one pull request outside the core repositories, from the last step on | repository and number |
| `hub.task` | one task, as today | gets the count of open to-dos |

- `hub.pull_record` is unique on repository, number, head and run where the kind is `review`, so a head has one review record per run and any number of records of the other kinds.
  It has an index on repository, number, head, kind and time, and an index on repository, number and time.
- `hub.task_todo_item` has an index on the record of origin and an index on repository and number of the pull request of origin, which reads the to-dos a pull request left.
  The table is not named `hub.task_todo`, because an index of that name on `hub.task` exists already.
- `hub.core_pull` gets the count of open merge blockers, the count of to-dos left, and for a release pull request the count of open to-dos of the tasks it contains.
- `hub.core_review`, `hub.core_pull`, `hub.core_pull_task` and `hub.core_pull_decision` exist for the core repositories only.
  From the last step of the work on, `hub.pull_record` also holds rows of pull requests outside them, with repository and number in clear, and `hub.pull_record_pull` holds one row per such pull request.
  That row holds its head and its task as the device names them in clear when a session of that task creates the pull request or pushes to it (the registrations of `github.create_pull_request` and `github.push`), never as a review names them, and the counts of open merge blockers and to-dos left.

- The tables are append-only in the sense of the rule that the hub does not delete: a state changes, a row stays, and each table is registered for history, bounds and backup like every other.
- A record has at most 50 findings and a task at most 200 open to-dos.
  A review that finds more records the 50 that weigh most and says in its summary that it stopped; the pull request is not ready for a review of details in that state.
  A review record whose to-dos would bring the task past 200 open to-dos is refused with its reason, and nothing of it is stored.
- The hub stores no code: a finding names file and line, and its text is sealed.

## The Agent API

| Call | Returns | Read |
|---|---|---|
| `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (exists) | also: the stored decision, the counts, the review record of each run at the head, the newest record of each other kind | two rows by key, then at most seven rows, each the first of an index range named above |
| `GET …/pulls/{owner}/{name}/{number}/records` | the records, newest first, 50 per page; outside the core repositories also its row of `hub.pull_record_pull` | the repository's organization by key, then one index range, and one row by key |
| `GET …/pulls/{owner}/{name}/{number}/todos` | the to-dos this pull request left, with their state, 50 per page | the repository's organization by key, then one index range |
| `GET /v1/orgs/{org}/records/{record}/findings` | the record and its findings, at most 50 | one row by key, the record's organization by key, then one index range |
| `GET /v1/tasks/{task}/todos` | the to-dos of a task, 50 per page | the task's organization by key, then one index range |

- The indexes of these ranges do not name the organization, so each read first compares the organization of the row that owns the range, read by key, and reads no range of another organization: that read answers nothing after one row by key.
- The stored decision is the row of `hub.core_pull_decision` with its blockers (`blockers`), written by the job `evaluation.decide` behind the switch `e93_agent_db_authority`.
  While the switches `pull_decision_read` and `e93_agent_db_authority` are both on, the answer of `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` carries it as the field `decision`, read by its key in that route's one statement, with that route's contract, right `org:member` and read log `read.org.pull`.
  With either off, the answer has no `decision`: without `e93_agent_db_authority` nothing keeps the rows fresh ([ADR-1869](adr/1869-e93-agent-db-authority-implementation.md)).
  Until the decision carries the conditions of a single merge request (ADR-1869 section 3: origin, the workgroup's kept constraints, grant, freeze, scope and pin), the page words a stored `merge` as "the pull request's own rules pass", never as "can merge".
- The route of the first row serves listed core repositories only (`contracts/api/pull.request.json`).
  From the last step on, the page of a pull request outside them reads its head and counts from its row of `hub.pull_record_pull` by key, returned with the first page of `…/records`, and its records, findings and to-dos through the other calls of this table: each call is one row by key and at most one index range; such a pull request has no stored decision.
- The texts come through the events of the workgroup, which the browser already reads and opens.
- The first step (records in addition, switch `pull_records`) serves the counts and the records at the head in the first row's answer (`counts`, `head_records`), the records of a pull request (`before` is the time and ID of the last record of the page before) and the findings of a record; the stored decision stays unserved until ADR-1869's change.
  The merge blockers it serves are those of the review records at the head the hub keeps, read with them, so a count of an older head is never shown.
  Every route is for members only, also for a public repository, and answers as an unknown route while the switch is off.

### Why every call stays within 100 ms

The limit and its measurement are those of [every hub API call answers within 100 ms](adr/1191-every-hub-api-call-answers-within-100-ms.md).

- Every read is a read by key or one bounded range of an index named above.
  No read counts, sorts without an index or joins more than the rows of one page.
- Every count the page shows is a column, changed in the transaction that changes what it counts; the count of a release pull request is changed by the job that transaction queues.
- Every write is one transaction with a fixed number of statements: the findings of a record and the to-dos they open are each one statement with several rows, bounded by the limits above.
- No call makes a GitHub request: the link line, the dispatch of checks and the recomputed decision are jobs queued in the transaction.
- No call opens a sealed text: the hub cannot, and the browser does it after the answer.
- Each new call and each changed one gets its row in the [hub call inventory](hub-call-inventory.md) with its statements and its measured time at the volume workgroup, before its switch is turned on.

## The page

`/github/:owner/:repo/pull/:number` becomes the one place that shows what the platform knows about whether a pull request can merge.

- First the decision the hub stores, with every blocker by name; a stored `merge` reads "the pull request's own rules pass", never "can merge", until the decision carries the conditions of a single merge request (section "The Agent API"); a pull request outside the core repositories has none.
- Then the reviews of the current head: run, model, passes, counts per class, and the findings, merge blockers first.
- Then the task and its to-do list, with the to-dos this pull request left marked.
- Then the checks, and the other records of the head.
- Then the earlier heads, folded, newest first, a page at a time.
- The page reads only the Agent API, shows what the database holds, and does not move while it is read: a new record appears as a line that offers to show it.

## Shapes

The tables (the to-dos in `hub.task_todo_item`), the closed lists and their storage exist (`agent_hub.records.lists`, `agent_hub.records.store`); the review record and its reads of the first step use them behind `pull_records`, and no other route or operation does yet.
These are the shapes the parts that build on them share; each part adds its schema to `contracts/` with its route or operation.
The built tables name a repository by its row of `hub.core_repo`, so they hold the core repositories only; the last step of the work changes that, and no index of them takes the name `hub.pull_record_pull`, which that step's table needs.

- The registration of a review record carries in clear beside the sealed parameters of `review.verdict`: repository (`owner/name`), number, head, run, the complete passes, the model number of each lane in lane order, and per finding in order its class, the harm of a merge blocker, and the to-do it finds not done when it reopens one.
  Its counts per class follow from the findings; the hub computes them.
  The refusals name their reason: `review_recorded` for a second review record of a run and head, `findings_limit` above 50 findings, `harm_missing` for a merge blocker without its harm, `open_todos_limit` when the task would pass 200 open to-dos; nothing is stored then.
- A record in an answer: `id`, `number`, `kind`, `head_sha`, `session_id` (null for a record of the hub), `task_id`, `at`, and `review` (null for every other kind) with `run`, `passes`, `models` and `counts` by class.
- A finding in an answer: `record_id`, `position`, `class`, `harm` (only for a merge blocker), `todo_id`.
- A to-do in an answer: `id`, `task_id`, `position`, `origin`, `record_id` and `finding_position` of a review's to-do, `pull` (the pull request of origin), `session_id`, `created_by`, `created_at`, `state`, `state_at`, `done` (pull request, head, and the session or person that marked it; null unless done), `dropped_by`.
  The route names a repository by `owner/name`.
- A change of a to-do (done, dropped, open again) and a new one name the organization and the task beside the to-do; a to-do of another task or organization is not found.
- A page holds 50 rows and the cursor of the next one: the time and ID of the last record, the position of the last to-do of a task, the ID of the last to-do a pull request left.
- The stored decision in an answer (`decision`, built, `contracts/api/pull.response.json`): null without a row, else `head_sha`, `assessed_sha`, `verdict`, `blockers`, `rule_version`, `assessed_at`, `facts_built_at`, `source_changed_at`, `on_head` and `covers`.
  `verdict` is the stored word (`merge`, `person`, `wait`, `blocked`, `unknown`, `ended`), `blockers` every code in stored order.
  `on_head` is true only when `head_sha` is the head of the same answer: it says only that the stored head is the answer's head, not how fresh the decision is; the job assesses at most 100 open pull requests per pass of 60 s, so a complete cycle can take several passes; `assessed_at` gives the time of the assessment.
  `covers` is always `pull_request_rules`: the decision covers the pull request's own rules and the hub-wide gates.
  A stored `merge` means that the pull request's own rules pass and no hub-wide gate is closed, never "can merge"; no verdict word is added or renamed.

## Order of the work

Each step is complete in itself and behind its own switch.

- Records in addition: the extended `review.verdict` stores the record while the comment is still posted, and the page shows the reviews.
  The parsed comment and the record of the same head must agree; a difference is counted and shown.
- The to-do list: table, operations, the list in the task and on the page, and the second condition of a finished task.
- The classes: prompts, `REVIEW.md`, the harms, the hub's writing of to-dos from a record, and the changed merge condition.
- The record decides: the hub takes reviews from records only, and the light checks start on the record.
- The comments end, repository by repository, and the link line is written.
- The other kinds of record follow the review, one kind at a time.
- All other repositories, after the core repositories: the hub keeps repository and number in clear for every pull request a task creates or pushes to through the platform, from the registrations of `github.create_pull_request` and `github.push`.
  It keeps them in a row of its own per pull request (`hub.pull_record_pull`), because `hub.core_pull`, `hub.core_pull_task` and the route `GET …/pulls/{owner}/{name}/{number}` serve the core repositories only.
  That row holds its head and its task as the device names them in clear when a session of that task creates the pull request or pushes to it (the registrations of `github.create_pull_request` and `github.push`), never as a review names them, and the counts of open merge blockers and to-dos left.
  It records them like those of the core repositories.
  Their light checks start on the Review 1 record and their Ready follows the record (section "The rules that change").
  In a repository whose workflows still read review comments, the light checks start on the comment, as today, until the hub decides CI there.
  A repository whose workflows read review comments ends its comments only once the hub decides Ready, CI and merge for it (section "Repositories that run a guard workflow"); its switch is per repository like that of a core repository.

Switches in `src/agent_hub/features.json`: `pull_records`, `task_todos`, `finding_classes`, `records_decide`, `pull_decision_read`, per repository the end of the comments, per kind of record other than `review` its start, and `pull_records_all_repositories`.

## What must be shown when it is built

- For every new call, its measured time and statements per the limit of 100 ms.
- A review whose only findings are to-dos lets the pull request merge and leaves the task open with exactly those to-dos.
- A review with one merge blocker holds the merge, and the stored decision names it.
- A merge blocker without a harm is refused.
- A second review record of the same run and head is refused.
- A to-do claimed as done and found not done is open again.
- With the comments ended, a full pull request from creation to merge makes no comment request to GitHub, counted by the hub's own request counter.
- The link line is the first line after creation and after every change of the text.
