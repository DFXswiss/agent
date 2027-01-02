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

On the same day the owner decided how the change is made: "ich will keine ergleichsphase, ich will hart umschalten".

- There is no time in which records and comments run side by side and are compared.
- Before the switch the comments hold exactly as today.
- From the switch on only the records hold, in every coordinated repository at once, and the platform writes no review, report, visual review, closing or notice comment on a coordinated pull request any more.
- Every part is built before the switch, because nothing falls back to a comment afterwards; the switch itself is one pull request (section "The one activation").

## What holds today

- A review is a comment on GitHub.
  The hub learns of a review by reading that comment and parsing its machine block (`agent_hub.pulls.a38_reviews`), and keeps the result as a row of `hub.core_review` and in the columns `review1_*` and `review2_*` of `hub.core_pull`.
- The review subagent runs under the rights profile `review`, which writes nothing on GitHub, so it answers with the comment's text and its parent session posts it ([coordinator mode](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md)).
- The CI gate starts the light checks when the Review 1 comment of a head arrives on GitHub ([no CI before Review 1](adr/902-no-ci-before-review-1.md)).
- Which reviews a merge needs is in [the A38 method](../a38.md#which-reviews-ready-and-a-merge-need) alone.
  The pull request quality rules of [`docs/a38.md`](../a38.md) say that a finding of a review is fixed in the pull request and not deferred.
- Behind the switch `e93_agent_db_authority`, the hub keeps one stored decision per open pull request of the coordinated core repositories in its own database and recomputes it from that database ([Agent database authority](adr/1869-e93-agent-db-authority-implementation.md)).
  No consumer reads that decision, the Agent API offers it only while `pull_decision_read` is on as well (section "The Agent API"), and it does not judge the conditions of a single merge request, which are judged outside it ([KONZEPT.md, open deviation of E-93](KONZEPT.md#d-offen)).
- The page `/github/:owner/:repo/pull/:number` exists ([web specification](spec/06-web.md), "Deep link of a pull request").
  It shows the tasks that touched the pull request, each with its one row of state, which includes the newest `review.verdict` of that task as "Review passed" or "Review rejected".
  It shows no A38 review comment, no finding and no record of Review 1 or Review 2.
- A task has a state and a title, and it may have sub-tasks: tasks of their own, each with its own assignee and status ([work management](adr/906-work-management.md)).
  A milestone has checklist items ([milestones](adr/1049-milestones.md)).
  A task has no list of what remains to be done.
- Besides reviews, these records are posted as comments today: the local CI report, the visual review, the release record, the coordinator's closing comment, notices that a pull request waits or is blocked, and the guard's own records wherever its code writes them.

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
- That job reads the current text right before it writes and writes exactly that text with the line first.
  An edit of a person that reaches GitHub between that read and that write is overwritten; this gap is accepted, and GitHub keeps the earlier text in the edit history of the description.
- The rule for pull request texts ([pull request text sections](adr/702-pull-request-text-sections.md), `CONTRIBUTING.md` "Pull request text") is amended: the line stands before the summary and counts for no limit.
  Both copies of the rule, the device's and the hub's, change together, and their parity test covers the line.
- The cost is one more write per created pull request; the measured hour had 14 creations.

How the line is built (pull request #2279, behind the switch `pull_page_link`):

- The hub decides at the registration: while the hub publishes its switch on, the runner names the repository of a creation or of a change of the text, and the hub answers the address without its number while the switch is on and it coordinates the repository (`agent_hub.operations.pullpage`); the runner appends the number and applies the answer, nothing more.
- A second write of a creation that fails leaves the pull request as it is: the runner logs it, and the creation's result stands.
- A creation of the session found again after a lost answer gets the line; a pull request somebody else opened is left as it is.
- A change through the platform that sends no text leaves the text as it is.
- What this step leaves without the line gets it from the hub's job of the next step (section "Order of the work").

How the hub's job works (pull request #2319, `agent_hub.pulls.page_link`, behind the same switch):

- An `opened` or `edited` delivery the relay hands to the pull reader notes the pull request in memory, bounded; the job waits a few seconds after noting it so that a newer delivery of the same pull request replaces the older one.
- When the delivery's text has the line first, nothing is read or written.
- Otherwise the job reads the pull request's current text from GitHub right before it writes; when the line is first, nothing is written, else it writes exactly that read text with the line first, once.
  Both requests go through the hub's coordination writer, DFX Agent's App with the operation `pull.text`, which writes nothing but the text, outside every request of the Agent API.
- A request without a usable answer, or one GitHub's rate limit answered, is tried again later with a fresh read, a bounded number of times.
- After a start of the hub, a switch-on or a note left out for its bound, the job reads the stored deliveries again in bounded pages.
- The one gap: an edit of a person between the job's read and its write is overwritten by the write; it is accepted, and GitHub keeps the earlier text in the edit history of the description.

### What a record is

A record is one entry of the platform about one pull request at one head.
Its kind comes from a closed list.

| Kind | Replaces today's | Who gives it |
|---|---|---|
| `review` | Review 1 and Review 2 comments, with or without findings | the reviewing session or subagent |
| `local_ci` | the local CI report | the session that ran the tests |
| `visual_review` | the visual review of screenshot baselines | the reviewing session |
| `release` | the release review and the security review of a release pull request | the main session of the task a person started for the review |
| `closing` | the coordinator's closing comment | the hub |
| `notice` | waits, blocks, cancelled or hand-started runs, lifecycle | the hub; a session for the reason of a wait or a close |

What a task found about a pull request outside a review, which it posted as a comment of its own, is no kind of record but a note (section "The notes of tasks").

A record has two halves.

- The clear half is a row of the hub: organization, workgroup, repository, number, kind, head, the session and task that gave it, the time, and the facts of its kind.
  For a review these are the run (1 or 2), the count of complete passes, the model of each lane, the counts of findings per class, and the auto-merge class it confirms.
  For a release record they are the type, the outcome, the count of findings and the base branch (section "How a release is recorded").
- The sealed half is an event of the workgroup with the text: the summary, each finding with its file and line, the prompt, the evidence.
  The row's ID is the reference of that event, as a milestone's checklist item is kept today ([milestones](adr/1049-milestones.md)).
- Only a record a session gives has a sealed half, because the session authors the event.
  The hub cannot author a sealed event: the author of an event is a user, a device or an agent (`hub.event.author_kind`, migration `0026_agent_own_identity.sql`), and the hub never holds the workgroup key (`agent_hub.mergepolicy.constraints`).
  A record the hub gives (`closing`, `notice`) therefore has only its clear half; its facts are codes, and the page words them from the catalog.
- A `notice` a session gives, the reason why it closed a pull request, has both halves.
  Who a pull request waits for stands in the hub alone (`hub.pull_person_wait`), never as a label on GitHub (ADR-1517, amendment of 2026-12-27).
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
  Recording such a pull request therefore needs the hub to keep repository and number in clear for every pull request a task creates, pushes to or rebases through the platform, from the registrations of `github.create_pull_request`, `github.push` and `github.rebase`; this concept names that change of the rule, and it is the last step of the work.
  Until that step the review of a pull request outside the core repositories stays a comment.
- `github.push` names a branch, not a number.
  The device maps the pushed branch to the open pull request that the operations of the same task name with that branch, as it resolves the pull request of a push for its registration today (`agent_runner.contexts.involvement`), and names that number in the registration.
  A push to a branch without an open pull request fills no row.
- A pull request outside the core repositories without such a registration, one a person opened on GitHub or one created before the switch, has no row.
  Its verdict is accepted without a record (`not_core`), and its review stays a comment, until a session of a task pushes to it through the platform, which fills the row.
- The hub checks the clear facts: the head is the head it keeps for the pull request, the session may review this pull request, and no other review record of the same run exists for the head.
  For a pull request outside the core repositories, from the last step on, the head checked is the head of its row in `hub.pull_record_pull`, and the right to review follows from the task of that row and the task of the session.
  The right to give a record stays with the row's task and the tasks of the organization's admins.
  A verdict of a session of any other task is accepted without a record (`other_task`) and names the row's task; while the records decide, no comment takes that record's place.
  A record an admin's task gives past the row's task is stored and decides as one of the row's task, and its audit row names both ([ADR-4405](adr/4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md)).
  Another head than the kept one refuses nothing at once, also in a core repository, and no verdict makes anybody read GitHub (ADR-4405).
  Outside the core repositories an accepted verdict takes the head from the session's own finished `github.get_pull_request` of the same pull request, which the runner names with the record.
  Without one the runner sends the registration again until an observation the hub makes on its own schedule names a head.
  When that is another one, the verdict is refused `stale_head`: the session reads the pull request, and gives the verdict once more only when GitHub still names its head.
  A read that named the kept head already moves nothing; the accepted verdict keeps its time, so an older read a later verdict names never brings back a head GitHub has left.
  Neither does one older than the hub's newest read that showed a head, also when an earlier version of the hub made it; the times and their order stand in ADR-4405.
  The 180 s of that wait run from the first time the verdict came, by a row the hub keeps (`hub.pull_record_wait`).
  They are no maximum of the elapsed time: the first repetition of the runner at or after them is decided, which without jitter comes after 196 s.
  Then, and at once where nobody could name the head, the verdict is refused `head_not_seen` and nothing is stored: the hub keeps another head and does not know whether the verdict's is newer.
  The session then reads the pull request again, at least five minutes after its last push through the platform, and gives the same verdict again, which is decided anew.
  Both refusals name the kept head.
- In the transaction that accepts the registration the hub writes the record row, one row per finding and, for a core repository, the row of `hub.core_review` and the review columns of `hub.core_pull`; the last two only while `records_decide` is on, which is turned on in the one activation, so a review is never counted from a record and from a comment.
  The rows are those the reader writes today from a parsed comment, with the record as their source instead of a comment ID.
  Everything that reads them today, the merge assessment, the plan of the pull request flow, the coordinator and the Pull Requests page, reads the same columns and does not change.
- The rights profile `review` may give this operation.
  The reviewing subagent records its own result, and the step in which its parent copies the text into a comment ends.
- The question "is there a Review 1 at the newest commit" is the read of one row of `hub.core_pull` by its key: `review1_on_head`.
  A review the hub carried over to that commit answers it as well (section "A review carried over to a later head").

How the first step decides the details (`agent_hub.operations.review_records`, check H3f of the registration):

- The session names its review's facts in the optional parameter `record` of `review.verdict`; its runner names them in clear as `review_record` beside the sealed parameters, only toward a hub that takes them, and a hub before it gets the registration it always got.
- "The session may review this pull request" means: the session's task has a link of it in `hub.core_pull_task`, in any role, as the hub ties every task that worked on, read or reviewed it.
  The repository must be a listed, coordinated core repository of the task's organization; otherwise the review stays a comment (`not_core`).
- Where the hub keeps no row of the pull request - a repository that is no listed core repository (`not_core`) or a pull request it has not read yet (`not_kept`) - it has nowhere to store a record, as before this step: the verdict is accepted as without the facts, no record is stored, and the answer and the verdict's result name the reason.
  After `not_core` the review stays a comment, as in every repository that is no listed, coordinated core repository.
  After `not_kept` it stays a comment only while `records_decide` is off; while it is on the hub counts no review comment there, so once the hub has read the pull request a new review subagent gives the verdict with its record again, since a second verdict of the same session at the same head is the `duplicate` of its first.
- A refusal is about the facts the session named: `rejected` with `params_invalid` and its reason, besides the reasons of the section "Shapes", `review_facts`, `finding`, `stale_head`, `not_reviewer` and `no_change_yet`, so the session corrects them.
  `not_reviewer` stands until the hub knows the task's link, which it learns only when the device has reported the end of the operation that made it, such as `github.get_pull_request` (`POST /v1/device/pr-involvement`).
  While that report is on its way the runner words the reason so: do not read the pull request again, give the same verdict again in a few minutes.
  The check is the same, and a verdict without a link still counts for nothing.
  `no_change_yet` refuses the record of either run for a head that changes no file against its base, by the reader's count for exactly that head or by the kept facts of auto-merge for its head and base, which stand against a count only when they are newer (`agent_hub.pulls.unchanged`): there is nothing a review could pass.
  The form allows 100 findings, so the hub refuses more than 50 with its own reason instead of a malformed registration.
- The same verdict given again under a new operation ID (the runner's dedupe tag of repository, number, head and session) is the `duplicate` of the first: the hub decides the record after the dedupe slot, so it never answers `review_recorded` for it.
- The decision keeps what the record check decided (the detail `review_record` of the decision's audit row), and a repetition of the registration answers exactly that: a reason only where the record check decided it, never one derived anew from later facts.
- While the switch `records_decide` is on, the record decides in the transaction that stores it: right after `agent_hub.records.store.insert_record`, `agent_hub.operations.review_records.record` calls `agent_hub.records.store.decide_review` (DFXswiss/agent#2296).
  It writes the row of `hub.core_review` with the record as its source and the review columns of `hub.core_pull` (section "What follows a record instead of a comment"); the frame `pulls` goes out after the commit when the columns changed.
  Off, the record writes no row of `hub.core_review` and no review column of `hub.core_pull`: the review comment alone keeps writing them; an accepted record then writes only `hub.pull_record`, `hub.pull_finding` and the counts.
  Every read that names review comments reads only rows with a comment ID (`reviews` of the pull request's answer, the reviewed head and the findings of the coordinator's Review 1 scope), so a row with a record as its source is never taken for a comment.
- Nothing compares a comment with a record (the owner's hard switch, section "The order").
  The first step built such a comparison where the second of the two arrived, with the counters `record_agreed` and `record_differed` of `hub.core_pull` and the field `counts.agreement` of the Agent API.
  It ends in the repository's way for ending code and contract fields: its code goes, the field leaves the contract with a record of the change under `contracts/changes/`, and the page shows no agreement.
  The two columns are no longer written or read; their stored values stay, because the hub deletes no stored data without a rule that allows it.
- The to-do a finding finds not done (`reopens`) is carried in the registration but not stored by this step: opening and reopening to-dos from findings is the step of the switch `task_todos`, which passes them to `agent_hub.records.store.insert_record` at the place `agent_hub.operations.review_records.record` names.

### The local CI record

The local CI record is stored by check H3g of the registration (`agent_hub.operations.local_ci_records`) while the switches `pull_records` and `pull_records_local_ci` are on (the switch of the kind, one line of `src/agent_hub/features.json`).
Owner decision of 2026-12-23: no comparison phase and one hard switch, so record and comment never count side by side in operation.
With `pull_records` or `pull_records_local_ci` off the report comment holds exactly as before; with both on the record is stored beside the comment, which still counts; with `records_decide` on as well the record alone counts.
How it decides the details the order left open:

- No operation is added: the registration of the `github.comment` that posts the report carries the clear facts, as `review.verdict` carries those of a review.
  So a local agent, the hosted orchestrator and every other device give it by the path that posts the report today.
- The runner reads the report's machine block with the guard's own parser (`agent_cli.local_ci.parse_comment`) and names the facts as `local_ci_record` beside the sealed parameters, only toward a hub of `limits.api` 13 or later whose device state publishes `limits.local_ci_record` true.
- The hub publishes the flags of every kind of record built behind a switch of its own in the device state (`agent_hub.records.kinds`): `limits.<kind>_record`, true exactly while `pull_records` and the kind's switch are on, and `limits.<kind>_decides`, true exactly while `records_decide` is on as well.
  The runner follows them and decides nothing about the switches (`agent_runner.operations.record_kinds`); a later kind adds its switch there and shares the path.
- Only a report of schema `dfx-local-ci/v2` names them, because only that schema names the base.
  A report of schema `dfx-local-ci/v1`, of another repository, with more than 32 jobs, a time out of the bounds of the columns or a machine block the parser refuses names only `{repo, number, unreadable: true}`, so the hub knows that the comment is a report; it is decided as a report whose facts break the bounds (`ci_facts`).
- The clear facts are the repository, the number, the head, the base, the time the run recorded (`ran_at`), whether the report says the repository is private, why it omitted its jobs (`markdown`, `readme`, `guard_docs`) and per job its ID, result, exit code, duration and time limit in milliseconds and the digest of its definition.
  The digest is the SHA-256 in lower-case hex of the compact JSON array of the job's ID, name, command and exact time limit in seconds as the report's machine block names them (`agent_cli.local_ci_gate.job_digest`, the one definition of the form, which the runner and the reader share).
  A command, a job's name, an output or a file is never named ([E-67](KONZEPT.md#e-67)); the hub keeps the digests in `ci_digests`, one per job, and the page does not show them.
- The hub adds the runner version of the registering device as it keeps it (`hub.device.runner_version`, null while unknown); the device does not name it.
- The session may record the run when its task has a link of the pull request in `hub.core_pull_task`, in any role, and the head is the head the hub keeps.
- While `records_decide` is off, no reason refuses the comment, because the comment is the one that counts.
  The comment is decided as without the facts, and the answer and the comment's result name whether a record was stored or why not: `not_core`, `ci_facts`, `not_kept`, `stale_head`, `not_linked` or `local_ci_recorded`.
- While `records_decide` is on as well, the record alone counts for a listed coordinated core repository, and the report comment is not posted.
  A stored record answers `local_ci_record: {accepted: true, post: false}`, the runner posts nothing, and the comment's result names `posted: false` without a comment.
  Every reason but `not_core` refuses the registration (`params_invalid`, the reason named in the answer), so a report that cannot become a record is neither stored nor posted and counts for nothing.
  `not_core` keeps the comment, as the records decide only for a listed coordinated core repository.
- No comparison of comment and record exists for this kind, and nothing counts their agreement: while the comment counts the record is in addition, and while the record counts there is no comment.
- A head has one local CI record per session and run: the row is unique on repository, number, head, session and `ran_at` where the kind is `local_ci`.
  A session that runs the tests again records a second run, and both stay.
  The same report posted again under a new operation ID is the `duplicate` of the first by the dedupe slot of `github.comment`, so it never answers `local_ci_recorded`.
- The record is stored when the registration is accepted, before the guard's report gate runs on the device, so a report the gate refuses keeps its record.
  It says what the session ran, not what the guard counts: the job set of `.github/a38.json` and the order to Review 1 apply where a reader takes the record.
  While the record alone counts, the device does not run the report gate before it posts, since nothing is posted; the reader judges the record.
- The record is clear only: the report's text stays the sealed parameters of its operation (and the comment while one is posted), and the hub writes no sealed half for it.
- While `records_decide` is on as well, every reader of the report reads the records of the head from the hub instead of the comments: `GET /v1/device/core-local-ci/{owner}/{name}/{number}?head=<sha>` (`agent_hub.records.device_local_ci`, only to a device of a workgroup of the core organization).
  It answers `records: false` with `switch` or `not_core` where the comments decide, and otherwise the head's records, newest run first, at most 20, each with its time, base, private flag, omission and jobs, each job with its digest.
- The approval gate, which carries the guard's judgment ([ADR-871](adr/871-agent-dfx-swiss-the-only-approval-authority.md) section 7), is that reader (`agent_runner.github.a38_local_ci`): its assessment judges the records of the head instead of the author's report comments, and a report comment counts for nothing then.
  It asks the hub only while the device state names `limits.local_ci_decides` true; with the flag off it reads the comments as before and makes no hub call.
  The reader checks the answer against its whole contract first: exactly the contract's keys, the asked head and pull request, at most 20 records of at most 32 jobs, every value in its pattern, closed list and bounds, and a time that is a date; anything else is an unreadable answer, never an exception.
  Each record is then written as the report comment its run would have posted (`agent_cli.local_ci_gate.as_comments`): created at its `ran_at`, by the pull request's author, with the changed paths of the guard's own inventory.
  The guard judges these comments with its own selection of the newest qualifying report (`a38_guard.select_gate_report`) and its own report gate (`a38.verify_report`, the report's facts, the independent confirmation of an omission), so no second selection exists.
  Because a rebuilt report names the guard's own changed paths, the gate's comparison of the report's paths with the pull request's holds for it whenever the guard knows its inventory, and decides nothing then; without the inventory the gate refuses the report as it refuses any other.
  An omitted suite still counts only where the guard confirms it on its own, from the pull request's files (`pull_is_markdown_only`), whatever the record says.
  A record names no job name and no command.
  The written report names the trusted policy's name and command of a job only where the record's digest equals the digest of that policy job.
  Otherwise it names a name and command the report gate refuses (`name does not match policy`, `command does not match policy`), as it refuses a report whose run executed another definition.
  The time limit is the policy's exact one where the digest matches and the record's milliseconds are that limit rounded, otherwise the record's own.
  A record stored by a session whose task has a link of the pull request takes the place of the author's report.
  The order to Review 1 is the one of a report: the latest possible start of the run, its time plus one second minus its longest job, must not lie before the Review 1 of the head.
  A local CI record keeps durations in whole milliseconds, rounded down for a run within its limit and up for one beyond it, and the order to Review 1 is judged at that resolution.
  The rule stays true: it refuses only a run that surely started before the review, and a run that started after it is never refused, because a duration rounded down only moves the latest possible start later, by less than one millisecond.
  The one consequence is that a run whose latest possible start lies less than one millisecond before the review is not refused; that is the record's resolution, since a finer unit would only move the same boundary and a stricter one would refuse a valid run.
  While the review records decide as well, that Review 1 is the clean, counting Review 1 record of exactly this head, its time the `review1.at` of the hub's answer of `GET /v1/device/core-reviews` (`agent_runner.github.review_records.Reviews.review1_at`).
  Without such a record no report counts then (`a38_guard.REVIEW1_UNRECORDED`, fail closed), and a run that started before it is refused with a reason that names the record (`a38_guard.REVIEW1_RECORD_LATER`); while the comments decide the reviews, it is the first defect-free Review 1 comment of the head as before.
  A read that fails after the hub said that the records decide for the repository counts no record (fail closed); a device that was never told so leaves the comments deciding, so a hub out of reach changes nothing while the switch is off.
- The guard's own GitHub workflow has no connection to the hub and keeps reading comments; no coordinated repository runs it any more, so the approval gate carries the judgment ([Repositories that run a guard workflow](#repositories-that-run-a-guard-workflow)).
- The page shows the record among the other records of the head, with passed or failed and the count of jobs per result, for members only, as every record.
- While both switches are off the hub ignores the field, answers every registration as before and stores nothing.

### Closing and notice records

The kinds `closing` and `notice` (DFXswiss/agent#2350, `agent_hub.records.hub_records`, migration `20261223201000_pull_record_codes`) follow the owner's decision of 2026-12-23: no comparison phase, and the comments end hard with `records_decide`.
Each kind has its own switch, `pull_records_closing` and `pull_records_notice` (section "Order of the work"), and the one activation turns both on with the others.

- With `pull_records` or the switch of the kind off everything of that kind stays as before: its comments are posted, and no record is stored.
- With `pull_records` and the switch of the kind on the hub stores each record of the kind, and every comment is still posted.
- With `records_decide` on as well, the record alone counts: nobody posts the closing comment, and the guard's notice asks the session for its notice record instead of a comment.
- Nothing compares a closing or notice record with a comment, because no reader decides on either; both are for the people of the workgroup and their agents.

Who writes which record, each in the transaction that writes what it records, in one statement:

- `closing`, the hub: the coordinator's step that closes a head whose reviews are clean and whose checks passed (`agent_hub.coordinator.store.step`): with a closing job, or without one while the hub leads the pull request and `records_decide` is on, because that job would hold no work.
  A draft whose Ready is left to its session still gets that job ([ADR-3371](adr/3371-a-finished-pull-request-names-what-holds-it.md) point 7).
  The codes of the record are `finished` and, for a review carried over from an older head, `review1_carried` or `review2_carried`.
  It is kept once per pull request and head (`pull_record_closing_once`); a second closing of the same head writes nothing.
  Only a task in the working mode `coordinator` has this step, so only such a task gets a closing record.
- `notice`, the hub: every order of the guard of open pull requests (`agent_hub.openpulls.store`), with the code `told` for a notice to the session, `started` for a new main session, `gave_up` for a started session that ended without a new head, and `review2_model` beside it when the order asks for a new Review 2.
  The guard's count of a person-wait is a notice with the code `waits_for_person` and the login of the wait, when it has a login's form.
  The guard's own once-rules (`core_pull_order_once`) are the records' duplicate rule: one record per order or count.
  A pull request without a responsible task gets no record, because a record belongs to a workgroup.
- `notice`, a session: `github.update_issue` with `state` closed, with the new optional parameter `notice` (`{text}`, sealed).
  Its runner names the clear facts beside the sealed parameters (`notice_record`: repository, number, whether it closes), only toward a hub of `limits.api` 13; the hub checks them (check H3h, `agent_hub.operations.notice_records`) and stores the record with the head it keeps and the code `closed`.
  The code `waits_for` with a login stands only on records from before 2026-12-27: no session records a wait for a person any more (#3317).
  `not_core` and `not_kept` store nothing and refuse nothing: the update is done, and its result names the reason, so a session says it in a comment instead after `not_core`, and with `pull.note` once the hub has read the pull request after `not_kept`.
  The notice names exactly what the update carries out: `github.update_issue` on a pull request changes only its state, so its notice goes with `state` closed alone, and `github.update_pull_request` never closes, so no notice goes with it; the runner refuses anything else with `params_invalid` before it registers.
  `notice_facts` (facts that name what the update does not carry out) and `not_worker` (the session's task has no link of the pull request) refuse the update with `params_invalid`.
  A second update under a new operation is a second notice, as a second comment was.
- Rule 1 of the guard reads the wait from the hub's own row (`hub.pull_person_wait`); GitHub carries no mark of it.

The facts are codes of one closed list (`agent_hub.records.lists.RECORD_CODES`, the CHECK `pull_record_code_list`), at most three per record, and a GitHub login only beside a person-wait.
The page words each code from its catalog (`records.code.<code>`) in the facts of the record's row, members only, as every record.
The hub's notices for cancelled and hand-started runs of the guard's workflow are not built: the workflow runs in no repository (section "Repositories that run a guard workflow").

### How a release is recorded

The kind `release` keeps the result of a review of a release pull request `staging` -> `main` that a person started (`agent_hub.release.review_page`, `agent_hub.release.review_runs`; the record: `agent_hub.operations.release_records`, check H3f (release) of the registration).

A person starts both reviews, the release review and the security review, on the page of the pull request, one button each:

- `GET /v1/orgs/{org}/release-reviews` answers every member of the organization the state of each review for exactly the present head: `not_started`, `running`, `passed`, `failed`, `unfinished` or `outdated` (the newest finished review is of an older head).
  While the newest review the pull request has at that head has no result, its state is shown.
  Otherwise the result is the one a release gate counts for the commit, also when another release pull request with the same head has it (section "How a release gate learns the result").
  The hub reads all of it from its own rows; nothing asks GitHub.
  `GET /v1/me/release-reviews` answers the same for every organization of the person that keeps the release, page by page; the page of the pull request asks it.
  Amended on 2026-12-28 ([ADR-3765](adr/3765-the-platform-decides-who-reaches-a-repository.md), not built yet): from its package RA-07 on it answers only who reaches the repository, and everybody else as for an unknown pull request.
- The button creates one ordinary task with `release_review` (`POST /v1/tasks`): the repository, the pull request, the type, the head, the tip of `main` and the start of the reviewed range, exactly as the page showed them.
  A release review reads from the tip of `main`; a security review builds on the newest finished security review of the pull request at another head and reads from that head, else from the tip of `main`.
- Only a person with a live grant to merge the repository into `main` starts one, and nothing starts by itself.
  The person's agent with full access, connected by the person or the hosted orchestrator, starts one like the person and with the person's grant ([ADR-4749](adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md)).
  The agent tool's `release review-start --pull --type` is that start: it reads the state, sends the same task with the hub's values and the same fixed order as the button, and `release reviews --pull` shows the state (`agent_platform.release_reviews`).
  The agent of a session starts none (`403 mode_needs_instruction`), so that no session orders its own review.
- A pull request of a fork is no release, also when its branch is named `staging`.
  The hub knows it from the facts it kept of any head; before it has any, a review starts only while the head is the tip of the repository's own `staging`.
- One review of a type runs per pull request and head: a second click, a second person or a reload finds the first (`409 conflict`, `exists`).
  After a failed one a person may start another at the same head, and its result counts.
- A review without a result whose task was closed, whose main session failed or was stopped, or in which nothing happened for 15 minutes is `unfinished`, never passed.
  Starting it again ends it in the same transaction, so from then on it takes no result; it is marked `closing`, and the job `release.review_close` closes its task and stops its sessions within half a minute, or about 35 s right after a start of the hub (`agent_hub.release.review_close`, ADR-1191).
  Until its task is closed the ended review takes no words from outside either.
- A start whose page is behind is refused: `stale_head` when the head moved, `stale_base` when only the tip of `main`, the range or the earlier review did.
- One session handles a review, whatever the organization preselects for its tasks.
- The task of the review the next one builds on is named to who reads its workgroup or may start one; every other member reads only its head.
- Nobody talks a running review into a result: its creation takes no to-dos; a prompt into its task, an entry on its whiteboard, a to-do a person adds and a working mode are refused (`409 conflict`, `release_review_running`), also the mode the hub switches on by itself; and a terminal of its sessions only reads.
  Its own sessions still add to-dos.

The result is the release record its main session gives:

- The session gives it with a `github.comment` whose optional parameter `release_record` names the facts, and its runner names them in clear as `release_record` beside the sealed parameters, only toward a hub that publishes `limits.release_record` true.
- The sealed half is the comment's text, the sealed parameters of the operation; the hub never reads it, and it is never posted: the text of a security review never reaches GitHub.
  Every `github.comment` of the task is stored as the result or refused, whatever the switches say; one without the facts, or while the hub takes none, is `record_required`.
  That holds for a comment on every repository, also after the review ended: the hub does not see where a sealed comment goes, so it cannot let one pass to another pull request.
- The dedupe slot decides none of these comments, because the same text may be the result of two reviews: a second comment of a review is `release_recorded`, also the same one under a new operation ID.
- The clear facts are the head, the type, the outcome and the count of findings the review reports against the head.
  The type is `release_review` or `security_review`, the outcome `pass` or `fail`, the count at most 1000, and a `pass` names no findings (`release_facts` otherwise).
  The base is the base branch of the review, never one the session names.
- They must be those the task was started for, and the session the task's main session (`not_started` otherwise); a review has one result (`release_recorded`).
- When the pull request's head moved during the review, the record is still stored for the review's own head: the page shows it as outdated, and the next security review builds on it.
- The suites are no type: people start them, and a repository's release gate reads their runs on GitHub.
- An A38 review comment (`a38_review`) carries no release record.

A session of any other task gives no release record, also when its task has a link of the pull request:

- Its comment that names one is refused with `not_started`, or with the first of `release_facts`, `not_release` (no release pull request) and `stale_head` (not the head the hub keeps) that holds.
- Where the hub keeps no row (`not_core`, `not_kept`), the comment is accepted and posted as without the facts, and the answer names the reason; while the record alone counts, `not_synced` refuses it instead of `not_kept`, and the session repeats it once the hub keeps the pull request.
- The same comment given again under a new operation ID is the `duplicate` of the first, because the hub decides it after the dedupe slot.

For both:

- The decision keeps what the check decided (the detail `release_record` of the decision's audit row), and a repetition answers exactly that.
- The kind has its own switch, `pull_records_release`, beside `pull_records`, and no phase of comparison (decided by the owner on 2026-12-23).
  With either of the two off the hub publishes `limits.release_record` false and stores no release record, so no review can be started (`records_off`), and a comment of an ordinary task is posted as before.
- The records people write by hand stay untouched (section "What stays on GitHub").

### A review carried over to a later head

A review record stays valid at a head that only takes the base branch in and leaves the pull request's own change as it was reviewed ([ADR-2930](adr/2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md)); that decision says what counts as the same change.
It also stays valid when the merge conflicted in nothing but Markdown and CSV files, and at a head whose own commits change nothing but CSV files that are plain data files ([ADR-3588](adr/3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).

- `agent_hub.pulls.review_carry` compares the heads in the hub's reader, never in a request: every two seconds it takes at most five open pull requests whose newest review record without a merge blocker names another head than theirs, of the listed, coordinated core repositories and as many of the others.
  It runs while `records_decide` is on, for every repository whose reviews are records, only for a pull request that always went into the repository's working branch and never for a release pull request.
  Outside the core repositories it needs `pull_records_all_repositories`, which gives such a pull request its row and its records, but not `pull_records_outside_hub`.
- `hub.pull_record_comparison` keeps one row per head and run: the reviewed head, both merge bases, the proof or the reason of the lapse, and the tip of the base it read (`kept_base`) where GitHub's history names no change of the base ([ADR-3099](adr/3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md)).
  A read GitHub fails on for a while is tried again; three refusals of another kind are the reason `unreadable`.
  So is an answer that names another commit than the asked one, or two that contradict each other.
- A proven comparison adds a record of the kind `carried_review` in the same transaction, with the run, passes, models, session and auto-merge class of the review and without findings, and writes the row of `hub.core_review` and the review columns as a review of the head does.
  A head that changes no file against its base inherits no review: its comparison is kept as `own_change`, whatever it proved.
  Outside the core repositories there is neither; the record itself is what the answers and the hub's Ready and merge read.
  A review of the head itself goes before it.
- The answer of the pull request names the origin of a carried review (`review.carried`) and the newest comparison of each run (`review_carry`); the page words both.
- `scripts/review_carry_proof.py` makes the same comparison in a clone, for a person or an agent without the hub.

### How a release gate learns the result

A release gate on GitHub cannot read the hub, so the hub writes the result of each review a person started on the head of the release pull request (`agent_hub.release.record_status`, the job `release.records`).

- Each finished review becomes one commit status on exactly the head it is of: `release record / release review` or `release record / Cloudflare security review`.
  Its state is `success` for a passed review and `failure` for a failed one, and its link is the page of the pull request the review was started from.
- The status says only passed or failed.
  The count of the findings and the text of the review never reach GitHub.
- Who may have a review recorded is decided here alone: a person with a live grant to merge the repository into `main`, which an admin or a merge manager gives and takes back.
  No list of logins on GitHub, such as an Actions variable, takes part.
- The job writes the finished review of each type that decides at the present head of every open release pull request of a coordinated repository.
  A result of an older head is written when the pull request returns to that head.
- A status GitHub did not take is sent again, first after 30 seconds and then after growing waits of at most 15 minutes.
  `posted_at` of the review is the time of the pass in which GitHub took it, so a restart of the hub loses none.
- Right before each status is sent the job reads again whether its review still decides at the present head; a result that no longer does is not sent.
- A status belongs to the commit: another release pull request into the same base with exactly the same head finds the result there already.
  So the reviews of the commit count together, whichever pull request they were started from.
  Reviews of two pull requests can overlap: a pass counts only when no review of the commit failed after the pass was started, so only a review started after a failure takes the failure away.
- DFX Agent's App writes it with the operation `status.release`, which writes these two statuses and nothing else ([ADR-1759](adr/1759-one-github-app-for-dfx-agent.md) section 3).

What a gate that reads them has to do:

- For each of the two names it takes the newest status on the head it judges that the App itself created (`dfx-agent[bot]`).
  Anyone with write access can post a status of any name, but not as the App; such a status neither passes nor blocks.
- Only the state `success` passes: a failed result, any other state, a missing status and a failed read never do.
- No status starts the gate: a person runs it again once both results are written.

### The notes of tasks

A task writes what it found about a pull request, its own or another task's, with the operation `pull.note` ([ADR-2925](adr/2925-notes-about-a-pull-request-stay-on-the-platform.md), `agent_hub.records.notes`).
This part is built and active without a switch.

- A note is a row of `hub.pull_note` with its class (`merge_blocker`, `task_todo`, `hint`, `measurement`), the head it refers to, its author's session and task and the time; its text is sealed in the operation's parameters.
- It is no kind of `hub.pull_record`: a record is never changed, while a note carries its delivery, and a loaded web client refuses an answer with a kind it does not know.
- The task responsible for the pull request gets the notes of other tasks as a notice of the kind `note` (`agent_hub.notices.note`).
- A note holds no merge and opens no to-do: only a review record does, and the responsible task judges the note on its merits.
- The page shows the notes in a card of their own (`ui/records/PullNotes.tsx`), the newest five and a link to the list page of all (`ui/records/PullNotesAll.tsx`), and a session reads them with `pull.note_list`.
- A `github.comment` that is a note and nothing else is refused on a pull request of a listed, coordinated core repository (`note_instead`).
  Comments that another part of the platform or a check reads keep their own rules: review comments, local CI reports, visual review comments, release records and the commands of the CI controller.
  So does the coordinator's closing comment, which a session posts unchanged while the hub does not keep the closing as a record; the runner knows it by its last fact line.
- Comments posted before stay on GitHub.

### What follows a record instead of a comment

- The review facts come from the records: the record of a review writes its row of `hub.core_review` (no comment, the pull request's author) and the review columns of `hub.core_pull` with their change rows, in the transaction of the registration that stores it (`agent_hub.records.store.decide_review`, called by check H3f); the reader parses no review comment into them any more.
  A comment without a record counts for nothing; rows of comments parsed before stay as history and authorize nothing.
  Each run counts the record of the current head, so a pull request that returns to an earlier head counts that head's records again; the counts of the review columns count every record of the pull request.
- The light checks of a head start when the hub stored the Review 1 record of that head without a merge blocker: the hub's flow plans the dispatch as it plans every other step ([hub orchestration](adr/1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md)).
  Those of a pull request no task leads start without a review ([ADR-1921, amendment of 2026-12-27](adr/1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md#amendment-of-2026-12-27-red-light-checks-show-before-staging)).
  It plans it with the planner's own conditions, on the assessment of the head before the record: nothing while the assessment holds the pull request or its light checks are not required.
  It records the dispatch as its intent in the same transaction; the job that carries out the flow's intents sends it, and no request waits for GitHub.
  The start waits for no fresh facts of the head (DFXswiss/agent#2569, `agent_hub.prflow.start`): without them it is planned and sent on the kept facts of the pull request, whatever their age, and only on what they can still answer.
  That is that the pull request is no fork's, that the base requires light checks and whether a person held it when they were built; the head, the clean Review 1, a conflict and a run seen come from the hub's own rows.
  What the build could not read is unknown and never means that no start belongs: nothing starts on a guess, a planned start waits for a later pass, and the error below follows.
  Ready and the merge still need fresh facts.
  Every pass plans the heads with a clean Review 1 and no planned start first, so a record stored while the hub restarts gets its start from the next process.
  A head with a clean Review 1 record to which a start belongs and that got none within two minutes is an error: the hub logs it and records the question `light_not_started`, which `GET /v1/orgs/{org}/pr-intents` shows.
  Both hold for the pull request with the results of a measuring run too, which has no record ([ADR-2852](adr/2852-the-hub-measures-develop-every-night.md) point 17): its two minutes run from the end of the run or the last move of its head.
  The two minutes run from the moment the start became possible: the record, the planned start, a reopening, or the end of a hold or a conflict, whichever came last.
  A planned start still follows for an hour (`store.LIVE_WINDOW`) but its last minute (`live.MARGIN`) as soon as the hub can send it.
  One that never left the hub for a reason that passes by itself is then planned again, and so is, at most six times, one GitHub refused for its rate limit before it accepted any request of it.
  One the hub dropped itself before it sent anything (`stale`) is planned again as long as the head still wants its start.
  A lasting refusal such as `not_found`, `cross_tenant` or a missing permission uses the start up ([ADR-1661](adr/1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md), "A lost start of the light checks").
  The recovery follows only a start that was sent, or used up by a lasting refusal or the last of those repetitions, and brought no run; the question `ci_lost` is recorded when the recovery brought none either, or when every attempt of one of them was lost.
  In DFXswiss/agent the recovery needs facts that prove a light workflow without a run until late enough after the start (`plan.Assessment.proven_at`): it starts only the workflows without one, and nothing that ran is retried.
  The question `ci_lost` after that recovery needs the same proof.
  When every attempt of the start was lost, the question needs no fresh facts of the head either.
  It is a record alone: no code sends it to a person.
  The workflow that listens for the comment ends with the comments, in the one activation.
  The rule itself does not change: no check with a runner before Review 1 of the current head, except where the rule names an exception, such as a pull request no task leads.
- The stored decision of the pull request is recomputed by the next cycle of the job that recomputes it today, which assesses every open pull request of a coordinated repository in every cycle; nothing is queued, because the job needs no queue, and the transaction of the record assesses nothing.
  Every assessment by the kept facts of a head, the stored decision, the merge executor's assessor, the hub's flow and auto-merge's decision of a task link, takes Review 1 and Review 2 from the review columns, never from the comments the facts were built from.
  The review columns count only a review of exactly the head, so the guard's carry of an earlier review to a head that only changed Markdown does not apply to a head the record decides: it waits for its own reviews.
  They count a review the hub carried over to a head that only takes the base branch in or changes only CSV files, whose record is a row at that head (section "A review carried over to a later head").
  The one other carry they count is the carry of the visual baselines ([ADR-1525](adr/1525-visual-review-of-screenshot-baselines-keeps-the-code-reviews.md)), by the visual review records (section "The visual review as a record").
  `one_review_authors` stands for no missing Review 2, neither for a merge nor for Ready; whether they wait for Review 2 is in [the A38 method](../a38.md#which-reviews-ready-and-a-merge-need).
  Like a parsed review comment, the record's review row makes the kept facts of the head stale until the reader reads the pull request again and builds them after that read; until then the decision names the missing facts.
  Nothing on GitHub changes with a record, so no delivery asks for that read: after its commit the record puts the pull request into the central reader's queue, and that enqueue is all the request does for it (DFXswiss/agent#2477).
  The start of the light checks is held back only by a run of a light workflow of the repository that was not skipped; the canceller's skipped `cancel older runs / ... / nothing to run` on every head is none (DFXswiss/agent#2477).
  A red fact of the head that is no light check, such as a row of the test runs the pull request may not ignore ([ADR-3374](adr/3374-a-new-ignore-of-a-test-row-names-its-repair-task.md)), holds Ready and the merge but never the start: while no required light workflow has a run of the head, its light checks count as missing, not as failed.
- The sessions of the pull request are told through the events they already read: the change rows of the pull request and its frame.
- The claim that reserves the one review comment of a head becomes the uniqueness of the record row, for every pull request whose records the hub stores; elsewhere the claim stays.
- Auto-merge takes the class a review confirms from the clear half of its record, never from a comment: while `records_decide` is off it reads the line `Auto-merge class confirmed: <class>` from the comment's text, which the hub cannot read in a sealed half.
  The record keeps that class (`hub.pull_record.automerge_class`, DFXswiss/agent#2425): the session names it in `record` of `review.verdict` only when the pull request's text declares a class and the review confirms it, its runner names it in clear toward a hub of `limits.api` 14, and the record's answer names it.
  With `records_decide` on, the two confirmations come from the counted Review 1 and Review 2 record of exactly the head, the same records that decide Review 1 and Review 2 in the review columns, read in the same statement (`agent_hub.automerge.review_columns`); a record without a class confirms none, and a carried head takes the classes of the carried records.
  The facts build keeps a declared class whose mechanical checks hold as `none` with `class_unconfirmed` and the class it owes (`class_owed`), and every decision on the kept facts lets it hold only when both records name it, so a decision without the switch never merges on it.
- Auto-merge's draft hold of a person ends, with `records_decide` on, when the Review 1 record of exactly the head is newer than the hold, as the newer Review 1 comment of the head ended it before (DFXswiss/agent#2425).
  The build reads no comment for the hold and keeps the time of a hold that holds (`draft_held_at`), and the decision reads the time of that record in the statement of the review columns.
  A carried Review 1, a record of another head or no record ends no hold.
- The coordinator's own carry-over of a clean review to a later head ([ADR-1468](adr/1468-carry-over-of-reviews-in-the-coordinator-mode.md), amended on 2026-12-31) judges nothing and counts for no open head while the records decide.
  A review stays valid then by the review record of [ADR-2930](adr/2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) or by the carry of the visual baselines, whose Review 1 the coordinator counts once the light checks of the head have a run.
  No Review 1 is scoped to an interdiff ([ADR-1476](adr/1476-scoped-review-1-of-a-later-round-in-the-coordinator-mode.md)) while the records decide: a later head is offered the reduced review of a conflict resolution or gets the full review ([ADR-3099](adr/3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md)).
- The devices that wait for Review 1 today read it from the comments: the hold of the full suite, the facts of the label `ci`, the order of the local CI report, the merge pre-check, the approval gate and the CI controller.
  They read the Review 1 record of the head from the hub instead.
  Every place reads it through one call of the Agent API, `GET /v1/device/core-reviews/{owner}/{name}/{head}?number=<n>` (`src/agent_hub/pulls/device_reviews.py`, `src/agent_runner/github/review_records.py`).
  The existing read of a pull request, `GET /v1/device/core-pulls/...`, does not fit: it needs a session and a number, and the CI controller, the approval gate and the hold of the full suite have no session or know only the head.
  The hub decides and the device applies its answer: `records` false while the switch is off or for a repository that is no listed coordinated core repository, and then the comments decide exactly as before.
  With `records` true only the record holds: no place falls back to a comment, and no comment counts.
  With `records` true the answer names, per run, whether a record of exactly that head exists, the time of the record, its merge blockers, the model of Review 2 and whether the hub counts it and finds it clean, as the review columns count it.
  The answer names no auto-merge class: the record keeps the class its review confirms (DFXswiss/agent#2425, section "Shapes"), but no place of a device needs it.
  Without a number the answer is for the one pull request whose current head is the head; an earlier head or a head of two pull requests then names no pull request and no review, so the place holds.
  A device learns the switch from its device state (`limits.records_decide`); once that names it off the device makes no further call, so nothing changes.
  Until a device has read its state once after its start it does not know the switch, so it asks the hub as well and the hub's answer decides: records and comments never decide side by side, also not at the start of a device.
  A device that is not enrolled has no hub that could have the switch on for it, so the comments decide there.
  While the switch is on or not yet known, a read that fails (no connection, a refusal, an answer outside the contract) counts no review: the place holds and names why.
  Outside the contract is every answer whose objects lack or add a key or carry another type or a time outside its ranges, whose facts contradict each other (a clean run that does not count or has merge blockers, a Review 1 that does not count, a run without a pull request), or that names another head or another pull request than the one asked; it never lets the comments decide.
  A read without a number takes only the pull request whose current head is the asked one; an earlier head is read by its number.
  Every place that knows the pull request names its number: the merge pre-check, the obligation after a merge, the facts of the label `ci`, the approval gate and the CI controller; only the hold of the full suite knows the head alone.
- The switch `records_decide` is one line for the hub, like every switch, and acts only on the repositories whose Ready, CI and merge the hub decides, each a listed one marked `hub.core_repo.coordinated` (an entry of `core_repos.json`), the scope of the hub's flow and of the stored decision.
  A repository the hub reads only for the overview keeps deciding by its comments, also with the switch on.
- The same switch ends the comments; they have no switch of their own and none per repository.
  While `records_decide` is on, the platform neither asks for nor posts nor needs any comment named in the subsection "When the comments end", in every coordinated repository at once; the session rules, the prompts and the refusals name the record.
  While it is off, everything stays as today.
- The switch is turned on only in the one activation, after every kind of record and every reader of it is built (section "The one activation"): the reader stops parsing review comments and the claim of the one review comment stops, so without records no review would count.
- A pull request that is open at the activation and has only review comments needs its reviews as records at its current head.
  Nothing is imported from its comments, and no comment counts afterwards.
  Its page says so in one sentence: "This pull request was reviewed by comments before the switch to records; its reviews count again once they are given as records at its current head."

### The visual review as a record

The visual review of screenshot baselines ([ADR-1525](adr/1525-visual-review-of-screenshot-baselines-keeps-the-code-reviews.md)) is the second kind that leaves GitHub (`agent_hub.operations.review_records`, check H3f, and `agent_hub.automerge.visual_carry`).
It is built behind its own switch `pull_records_visual_review` and has no phase of comparison.
The record is stored only while `pull_records` and `pull_records_visual_review` are on; the comment is still posted then.
The record alone counts, no visual review comment is posted and every reader of the carry reads the record only while `records_decide` and `pull_records_visual_review` are on.
With either switch of a pair off, that part is exactly as today.
With `records_decide` and `pull_records_visual_review` on but `pull_records` off, the visual review comment is refused and nothing is stored, so no visual review counts; the switches therefore turn on together in the one activation.

- Who gives it: the reviewing session, with the rights profile `review`, through the existing operation `review.verdict` and its new optional parameter `visual` (the reviewed head, the defects and the changed baselines as `agent a38 visual-record` lists them).
  The verdict's outcome is its result: `passed` is an approval without a defect, `rejected` names at least one.
  A verdict names `record` or `visual`, never both.
- The clear half: the head, the reviewed head whose code reviews it carries, `approved` or `rejected`, the number of defects, the number of changed baselines and their SHA-256 digest (`agent_cli.a38_visual.files_digest`), in five columns of `hub.pull_record`.
  The paths and the blob SHAs stay in the sealed half, the verdict's sealed parameters; the runner computes the digest from them, so the hub compares exactly the changed baselines without seeing a path.
  No file content and no image is kept anywhere ([E-67](KONZEPT.md#e-67)).
- The duplicate rule: no uniqueness per head.
  A later rejection must withdraw an earlier approval, as the newest visual review comment of a reviewed head decides today, so any number of visual records stand at a head and the newest of a head and reviewed head decides (by time, then ID).
  The same verdict of the same session and head under a new operation ID is the dedupe slot's `duplicate`, as for every verdict.
- The hub checks: a listed coordinated core repository (else `not_core`, accepted without a record), a kept pull request (`not_kept`), exactly its head (`stale_head`), a link of the session's task (`not_reviewer`), and the facts (`visual_facts`: another head as the reviewed head, an approval exactly without a defect, at most 50 defects, 1 to 100 baselines).
  It also refuses a head that is known to change no file (`no_change_yet`).
  An accepted record moves `hub.core_pull.changed_at`, so the kept facts of the head are built again.
- While `records_decide` and `pull_records_visual_review` are on, the answer is `{accepted: true, decides: true}` and the session posts no visual review comment.
  Then a `github.comment` whose text is a visual review record names `visual_comment` and is refused with `visual_recorded` on a listed coordinated core repository.
- The carry while `records_decide` and `pull_records_visual_review` are on: the facts build of a head that has visual records adds the fact `visual_carried`, each reviewed head the carry keeps with the ID of its deciding record.
  It judges them as ADR-1525 judges the comments: descendants, only baselines changed, the newest record approved for exactly those baselines, every baseline a regular file and a whole PNG at both ends.
  The review columns count a run without defects of such a reviewed head for the head while that record is still the newest of the two heads, so a later rejection withdraws the carry at once, before the next build.
- The page shows a visual record among the records of its head with its result, its number of baselines and defects and the reviewed head, for members only like every record.
- The devices that read Review 1 from the hub ([DFXswiss/agent#2345](https://github.com/DFXswiss/agent/pull/2345)) read the review records of exactly the head; they see no carried review yet, so a carried head waits there for its own Review 1 until they read the review columns.

### What stays on GitHub

- The code, the title and the text with the link, and the checks of GitHub Actions.
- What people write there by hand; the hub keeps reading it, and no rule of the platform depends on a comment, except the three below.
- The release gates of DFXswiss/agent, DFXswiss/app and DFXswiss/wallet-api read the release records people write there by hand.
  Such a record counts only when a listed recorder with write access wrote it as a person; a record of a bot never counts.
  The gates of DFXswiss/front-api and of one private repository read the statuses the hub writes instead (section "How a release gate learns the result").
  A replacement of those gates is the decision of the repository's admins and no precondition of ending the platform's comments.
- The review rule of the guard holds a pull request while a review thread is unresolved, unless the newest decision marker of a thread a person opened allows it.
  A review thread is what people write by hand, so the rule keeps reading it; no record replaces it.
- The owner's Review 2 waiver is a comment of a listed account whose first line names the head (`ohne review 2: <head commit> <reason>`).
  It is a decision of a person and stays a person's comment; it is no fact of the hub ([hub orchestration](adr/1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md)), and no account is listed today.
- Records posted before the change stay where they are; the hub has parsed them already and keeps their rows.
- Until the last step of the work, the review comments of pull requests outside the core repositories (section "How a review is recorded").

### Who sees a record

- Records are visible to members only (decided by the owner on 2026-12-23).
  Amended on 2026-12-28 ([ADR-3765](adr/3765-the-platform-decides-who-reaches-a-repository.md), rule [E-103](KONZEPT.md#e-103), not built yet): from its package RA-07 on, only to members of a workgroup the repository is assigned to and to admins of the organization.
  This holds wherever this file says "members only".
- This holds for public repositories too: a visitor without an account sees on GitHub the code, the title and the text with the link, and the page behind the link asks for a sign-in.
- Until the last step of the work, the review of a pull request outside the core repositories is still a comment on GitHub, in a public repository visible to everyone; `KONZEPT.md` keeps this as an open deviation.

### Who can merge on GitHub

- The hub writes no commit status for its decision: GitHub does not learn whether a pull request may merge.
  The results of the two reviews of a release are the one thing it writes there (section "How a release gate learns the result").
- Write access to the coordinated repositories is held by admins only.
  Every employee works and merges through the platform, where the stored decision binds.
- An admin can merge on GitHub by hand; that is intended and is no gap of this concept.
  The hub learns of such a merge through its delivery, as of every other.
- Whoever may merge on GitHub may do it on the pull request's page of the platform as well, through their own GitHub account ([ADR-3726](adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)).
  The stored decision binds the hub and the sessions; there it shows the person the conditions to name.

### Repositories that run a guard workflow

No coordinated repository runs the guard workflow any more.
Three places read `.github/pr-guard.json` and the comments today, and all three switch in the one activation.
The approval gate, the platform's check run `agent/approval`, runs the guard's assessment live and read only (`src/agent_runner/github/approval_gate.py:476` calls `assess_pull`, which returns at `src/agent_cli/a38_guard.py:3662` without writing).
It reads the review comments (marker `A38-REVIEW:v1`, title and machine block) and the author's local CI report (`DFX-LOCAL-CI:v1`), and applies the keys `one_review_authors`, `a38.enforce`, `a38.exclude` and `public_ci_on_github`.
From the activation on it reads the review records and the `local_ci` record instead; the same keys apply to the records, except `one_review_authors`, which waives no Review 2 while the records decide.
The CI controller reads `lifecycle.light_workflows` and dispatches those workflows after the Review 1 comment of the head (`src/agent_runner/ci/github.py:1084`, `src/agent_runner/ci/controller.py:1516`); from the activation on the hub's flow dispatches them on the Review 1 record.
The former guard workflow alone looked up its own comment by the guard's marker and published it (`src/agent_cli/a38_guard.py:3690` to `src/agent_cli/a38_guard.py:3693`, `src/agent_cli/a38_guard.py:4015`).
Its lifecycle reads `lifecycle.required_workflows`, `lifecycle.ignored_workflows` and `lifecycle.auto_ready` (`src/agent_cli/pr_lifecycle.py:1124`, `src/agent_cli/pr_lifecycle.py:1151` and `src/agent_cli/pr_lifecycle.py:1388`), which concern checks and Ready and not the comments.
The publication and the lifecycle run only where the workflow is installed and end with it (section "What ends when the comments end", "The guard's workflow code").
Two of the coordinated repositories run a review bot of their own as a workflow, whose comment nothing reads.
A repository leaves comments only when the hub decides Ready, CI and merge for it, which holds for every coordinated repository.
All of them leave together in the one activation; no switch is per repository, and no record is stored beside a comment.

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
| `rule` | Running code breaks a binding rule of the platform, such as the maximum response time of an endpoint. |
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
A sub-task ([work management](adr/906-work-management.md)) is a task with its own assignee, status, sessions and place on the board; a to-do has none of these, is done by a pull request of the same task or a merged one of another task, and is written by a review from a finding.
A checklist item ([milestones](adr/1049-milestones.md)) belongs to a milestone, not to a task.

- A to-do is a row of the hub with the task, its position, its origin, its state and, where it came from a review, the record, the finding and the pull request of origin.
  Its text is a sealed event of the workgroup, like the text of a record.
- Origins: `order` (written when the task was ordered or planned), `review` (a finding of the class `task_todo`), `person`, `session`.
- States: `open`, `done`, `dropped`.
  `done` names the pull request and head that did it; `dropped` is given only by a person and names that person.
  A done or dropped to-do is open again when a review finds it not done, or when a person reopens it; it then names no pull request and no person who dropped it, and its audit row names the person who reopened it.
  A row is never deleted.
- The task row keeps the count of open to-dos, changed in the same transaction as the to-do, so no read counts.
- A task without a pull request has the same list: the list belongs to the task, not to the pull request.

Operations, the same for a session, a local agent and the hosted orchestrator, and the same actions in the web client:

| Operation | Does | Who may |
|---|---|---|
| `task.todo_list` | returns the to-dos of a task | every session of the task and every review of one of its pull requests |
| `task.todo_add` | adds one to-do | the same, and a person with write rights |
| `task.todo_done` | marks one done, with pull request and head | a session of the task, and a person |
| `task.todo_drop` | drops one | a person or their agent with full access, never a session |

A review does not call `task.todo_add` for its findings: while the switches `finding_classes` and `task_todos` are both on, the hub writes the to-dos of a review record itself, in the transaction that stores the record, for the task responsible for the pull request (ADR-2294 point 6).
With either switch off a review record opens and reopens no to-do, and its findings are stored as before the switches.
That is the task the database keeps in `hub.core_pull.responsible_task` from `hub.core_pull_task`, which check H3f reads by the pull request's key without a lock and the registration passes to `agent_hub.records.review.store_review`.
The registration holds its row where it holds the row of the session's task, both in one statement in the order of their IDs, and the pull request's row after them.
The held row of the pull request names the responsible task again, only while both switches are on and a finding could open a to-do.
When it is no longer the task read and held, the registration answers `503 unavailable` with `Retry-After`, stores nothing, and the runner sends it again with its backoff for a `5xx`.
H3f refuses before anything is written what the storage would refuse: a to-do to open again without a responsible task, of another task or not done (`finding`), and a list that would pass 200 open to-dos (`open_todos_limit`).
A pull request without a responsible task keeps its `task_todo` findings in the record and gets no to-do.
Outside the core repositories, while `pull_records_all_repositories` is on, the task responsible is the task of the pull request's row in `hub.pull_record_pull`, and its to-dos are opened and opened again by the same path and lock order.
With the switch off, check H3f sends exactly the statements it sent before, in the same order.
With it on, check H3f reads the repository's listing in the place of the statements that read the repository before (`agent_hub.records.review.RESPONSIBLE_LISTED` for `RESPONSIBLE_OF`, `agent_hub.operations.review_records.REPO_LISTED` for `REPO`), so a listed repository sends as many statements in the same order.
Only for a repository the organization does not list at all it reads that task by the row's key without a lock (`agent_hub.records.review.RESPONSIBLE_OUTSIDE`), the registration holds it with the session's task, and the held row names it again; another task there is `503 unavailable` as above.
The reviewer cannot forget it, and the finding and the to-do cannot differ.

### How the to-do list is built

The details this concept left open, decided in its sense when the list was built (switch `task_todos`):

- A session's to-do takes the ID of its `task.todo_add`, so its text is the sealed parameters of that operation; a person's to-do takes the ID the client sealed its text under, the event `task.todo` of the task's workgroup, stored before the to-do itself.
- A review's to-do has the words of its finding: `text` of the finding in `record`, 1 to 300 characters, sealed in the parameters of the `review.verdict` and never in the registration.
  The hub names the verdict by the review record (`review_texts`, #4476): its operation decided at the time of the record in the record's session, so to-dos from before the change are read as well.
  A finding without `text`, as every verdict before the change has it, shows the verdict's whole summary (`review_summary`).
  A to-do opened again by a later record keeps its record of origin and its words; the later verdict's summary says why it is not done.
- `task.todo_list` and `agent-platform todo list` return every to-do with its text and never with null: without readable words the text says why (`agent_runner.queries.todo_words`).
- A session acts on the list of its own task; a review runs as a subagent of the task whose pull request it reviews, so "every review of one of its pull requests" is a session of that task.
- `task.todo_add` is in the class `ask`, so a review session, whose profile does not write, may add one; `task.todo_list` is `read`, `task.todo_done` and `task.todo_drop` are `write`.
- The hub denies `task.todo_drop` to every session (`rights_denied`); a person drops a to-do in the web, with `agent-platform todo drop`, or through the hosted orchestrator, which runs that command for its person.
- `done` names a pull request of a listed and coordinated core repository of the organization by `owner/name`, number and head; another repository is not found, because the table names core repositories only until the last step of the work.
  A repository the hub reads only for the overview is what an unlisted one is ([ADR-1516](adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 2).
- Answers name a repository by `owner/name`, never by its row ID.
- A refused session operation answers its reason with an existing operation error: `not_found`, `limit_exceeded` for 200 open to-dos, and `params_invalid` for a to-do that is not open (`todo_state`) or an ID that is taken (`todo_exists`).
- A repeated registration writes nothing and answers the to-do as it stands.
- `task.complete` carries an empty clear field to a hub that knows the second condition, which answers the refusal with the count of open to-dos; a device that does not know it is not asked.
  The hub's own booking holds the task all the same: at the end of the turn, in the report of an outcome (`waiting` `todos_open`) and in the job `contexts.pulls_done`, which takes no task with an open to-do as a candidate.
- Each of these reads the kept count of the task row, never the rows of the list.
- No migration: the tables, the kept count and their checks exist.
- The to-dos a pull request left are listed in the agent tool without their texts, since they belong to tasks of several workgroups; the list of a task opens them.
- A to-do is done by a pull request of its own task at the head the hub knows: the row of `hub.core_pull` names the task as its responsible task (kept from `hub.core_pull_task`), and the head is that row's `head_sha`.
- A merged pull request of another task does a to-do as well, at the head the hub knows, when it is of the repository of the to-do's pull request of origin; a to-do without a pull request of origin takes one of any repository named above.
  The work is then on the target branch, whoever did it, and a task no longer stays open for work a sister task has merged.
  The repository is compared by `owner/name`, so it stays the same one when the organization lists or unlists it.
  A to-do of another task answers exactly as one that does not exist, whatever repository it came from.
  An open or closed one of another task does none: nothing says yet that its work arrives.
  A review that finds the to-do not done opens it again, as before.
- Any other pull request is not found (`pull`); another head is refused (`head`: a conflict for a person, `params_invalid` for a session), also a newer head the hub has not read yet, until it has read the push.
- A person's add, done, drop and reopen take the global audit lock before the task's row, the order of every writer of `hub.task` ([data model](spec/02-data-model.md), `hub.core_pull`).
- A person reopens a done or dropped to-do (#2411) beside done and drop, with the same rights: `POST /v1/tasks/{task}/todos/{todo}/reopen`, the action "Reopen" of a done or dropped row in the web, and `agent-platform todo reopen`.
  It takes the audit lock, then the task's row with its count within 200 open to-dos, then the to-do, and writes one audit row `task.todo_reopen` naming the person.
  An open to-do is a conflict (`todo_state`); a session has no operation for it, because only a person or their agent with full access undoes what was done or dropped.
- A repetition reads the list only while the switch is on, refuses a clear field its type cannot have (`params_invalid`, `/task_todo`), and carries the first registration's field unchanged.
  Its digest is kept in the detail of the operation's audit row `operation.accepted` (`task_todo`), the place where the hub already keeps what a repetition is checked against, so no table is added; another field is `id_conflict`.
  The work runs before that audit row, which also keeps whether this operation's work was refused (`task_todo_refused`), so a repetition answers what its own operation did, never another operation's success.
  The same field answers the to-do as it stands now when its work was done (also when the to-do was opened again since), else the refusal the facts give now; when they hold now, the work was refused for facts that changed since, and the answer is `params_invalid` with `first_refused`: the to-do stays open, and a new operation does it.
- The list of a task and its writes are for members of the organization: support under a workgroup release finds no list (not found), and the read leaves no first access.
- The to-dos of origin `order` come with the order itself: creating a task and its first prompt (`POST /v1/tasks`) may carry a list of to-dos, at most 20, each a sealed event `task.todo` of the new task whose `ref` is the to-do's ID, as a person's to-do.
  The hub stores them in the transaction that creates the task, at positions 1 to n in the order of the list; it reads only the clear headers and never parses the prompt, whose text stays sealed.
  Each to-do of an order keeps as `created_by` the author who signed the creation and its events: the person, or the person's agent with its own identity (ADR-082); the responsible person is the task's owner.
  Each also keeps as `text_event_id` the ID of the event `task.todo` the creation stored as its text.
  The bound of 20 keeps the creation within its maximum by construction: one more statement each for the task's organization, its count and the to-dos, besides the events of their texts; a task gets more to-dos afterwards through the routes of a person.
  A to-do ID that exists already refuses the whole creation (`todo_exists`).
  A repetition of the creation names the same list with the same event IDs in the same order, the events the creation stored; another event of the same to-do is `id_conflict`, and an event without a UUIDv7 as its ID is `request_invalid` with its pointer before any lookup.
  A text of an order is the event `text_event_id` names, and only that event: it must open, and its `ref` must be the to-do and its author `created_by`.
  Every answer of a to-do carries `text_event_id`, a column of the row the answer already reads, null for every other origin (no further statement).
  An event that does not open, or a hub that does not send the field, gives no text; a later event of the same writer never replaces it.
- Built: the hub part of the to-dos of an order, behind `task_todos` (pull request #2402; its statements in the inventory entry of the call, [V7](hub-call-inventory/V7.md)); the new-task form of the web client and `agent-platform task create` follow in their own pull requests.
- Built: the web part of the to-dos of an order, behind `task_todos` (pull request #2410): the field "To-dos" of the form "New task" seals each text in the browser as the `task.todo` of the new task under a new UUIDv7 `ref` and sends them as `todos`, at most 20 with a sentence at the limit ([06-web](spec/06-web.md) §4.1).
  The web reader reads the text of an order's to-do only from the event `text_event_id` names.
- Built: `agent-platform task create --todo` and `task capture --todo` (pull request #2412, `agent_platform.ordertodos`), only while the hub reports `task_todos` on, and `text_event_id` in every answer of a to-do (a column of `TODO_COLUMNS`, contract `task_todo`); `todo list` reads a to-do of an order only from the event `text_event_id` names.

### What a review does with the list

- It reads the list first.
  What stands there as open is known and is not reported again; this is the list of what was already decided, kept by the platform instead of copied into each prompt.
- It checks every to-do the pull request claims as done.
  One that is not done is a finding of the class `task_todo`, and the hub opens the to-do again.
- It checks the pull request against the task: what the task asks and the pull request does not do is a to-do, not a merge blocker.
- It reports a merge blocker only with its harm.

### The rules that change

- Merge: the reviews of [the A38 method](../a38.md#which-reviews-ready-and-a-merge-need) exist at the head, and no review recorded there has an open merge blocker; the other conditions (checks, conflicts, approvals) stay as they are.
  The count of to-dos is no condition.
  This replaces "Review 2 reports zero defects" in [a merge never waives Review 2](adr/1153-a-merge-never-waives-review-2-or-its-fixes.md) and the field `blocks_merge` of the review's machine block, which becomes the count of merge blockers.
  A Review 2 block carries that count as `merge_blockers`, equal to `defects`, in the place of `blocks_merge` ([ADR-2294](adr/2294-three-classes-of-finding-and-the-merge-condition.md)).
  The hub's merge assessment and the stored decision name an open merge blocker as the rule `merge_blockers`, counted over the review records at exactly the head they assess, not read from `hub.core_pull.open_blockers`, which keeps the count of an older head after a push; a head without a review record is an unknown count, which holds the merge and never counts as met.
- Ready: the same holds for Ready.
  The condition "a clean Review 2 comment" of [no Ready before Review 1 and Review 2](adr/1298-no-ready-before-review-1-and-review-2.md) becomes, where Ready waits for Review 2, a Review 2 record without an open merge blocker at the head, and its refusal `review2_defects` counts merge blockers only.
  The Ready rule is judged by an assessment of its own, not the merge assessment: `agent_hub.operations.readying` decides through `agent_hub.prflow.facts.FactsAssessor`.
  While the switch `records_decide` is on, that assessor takes Review 1 and Review 2 from the review columns of the pull request, which only review records set then.
  While it is off, a comment written while the switch `finding_classes` is on already counts only merge blockers in `defects`.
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
- That count is a kept column of the release pull request's row (`hub.core_pull.contained_open_todos`).
  A job changes it, queued in the transaction that changes the count of open to-dos of a contained task or the contents of the release.
- An open release pull request contains the merged pull requests of its repository whose stage for the release's base is `outstanding` and that are on the release's head: merged into the head, or with their stage for the head `reached`.
  The stages are the rows the job `glance.stages` keeps in `hub.core_pull_stage`.
  So the release from `develop` into `staging` contains what was merged into `develop` and is not in `staging` yet, and the release from `staging` into `main` contains what reached `staging` or was merged into it and is not in `main` yet.
  The tasks it contains are the tasks linked to those pull requests (`hub.core_pull_task`), each once, and its count is the sum of their open to-dos, 0 without one.
- The queue is `hub.release_todos_due`, one row per repository, written while the switch `task_todos` is on and as the last write of the transaction that changes what a count depends on.
  Those are a change of a task's count of open to-dos, a stage row that is new or whose state changed, a new task link of a merged pull request, and a release pull request that is new or whose state, base or head changed.
  The job `records.contained` counts every open release pull request of a queued repository in one statement, the oldest request first, and marks the row counted only when no newer request came during its count.
  Every request raises a counter of the row, and the mark compares that counter, not the request time, so a second request with the same time during a count stays open as well.
  A release pull request that is no longer open keeps its last count; the count holds nothing, and nothing reads it for a merge or a release.
  While the switch is off, nothing writes or reads the queue and no statement of any path changes.
- A repository's own release gate keeps reading what it reads today: the release records people write by hand, or the statuses the hub writes (section "What stays on GitHub").

### After the merge

- The task stays open with its to-dos, and its session goes on with them: it opens the next pull request of the same task.
- A session that rests while to-dos are open and no pull request of the task is gets woken by the job `supervision.todos`, once for each state of the list, with a prompt that names them ([ADR-4681](adr/4681-the-hub-closes-delivered-tasks.md) section 3).
  After two wakes under one input of a person, or a wake that changed nothing or never arrived, the task shows `blocked/pulls_unfinished` to people.
- A to-do that is no longer valid is marked done with the merged pull request that settled it, so it keeps no task open for ever; the hub itself never drops one.
- The page of the merged pull request shows the to-dos it left, with their state.
- A to-do with a switch: the switch is turned on by its own pull request only when the to-dos that name it are done.

## Data model

Clear columns only; every text is a sealed event.

| Table | One row is | Key and indexes |
|---|---|---|
| `hub.pull_record` | one record | ID; the unique index and the two indexes below |
| `hub.pull_record_comparison` | one comparison of a head with the head a review names | record and head; per head and run one, with its repository and number or its row of `hub.pull_record_pull` |
| `hub.pull_finding` | one finding of a review record | record and position; class, harm, the to-do it opened |
| `hub.task_todo_item` | one to-do | ID; index on task and position; the two indexes of origin below |
| `hub.core_review` | one review, as today | gets the record as a second possible source |
| `hub.core_pull` | one pull request, as today | gets the counts below |
| `hub.core_pull_decision` | one decision, as today | read by its key |
| `hub.pull_record_pull` | one pull request outside the core repositories, from the last step on | repository and number |
| `hub.task` | one task, as today | gets the count of open to-dos |

- `hub.pull_record` is unique on repository, number, head and run where the kind is `review`, so a head has one review record per run and any number of records of the other kinds.
  It is unique on repository, number, head, session and `ran_at` where the kind is `local_ci`, so a session records each of its runs once.
  The facts of a local CI record are nullable columns of the same row, set exactly for that kind: the base, `ran_at`, the runner version, whether the repository is private, the reason of an omission, and per job in order its ID, result, exit code, duration and time limit as five arrays of equal length, at most 32.
  It has an index on repository, number, head, kind and time, and an index on repository, number and time.
  A `closing` or `notice` record names its facts in `codes` (`text[]`, NULL for a record written before) and a person-wait's GitHub login in `login` (`text`, NULL); a partial unique index keeps one closing record with codes per repository, number and head (section "Closing and notice records").
- `hub.task_todo_item` has an index on the record of origin and an index on repository and number of the pull request of origin, which reads the to-dos a pull request left.
  A to-do of a pull request outside the core repositories names the row of `hub.pull_record_pull` instead of a repository, both as its pull request of origin and as the pull request it was done by.
  The table is not named `hub.task_todo`, because an index of that name on `hub.task` exists already.
- `hub.core_pull` gets the count of open merge blockers, the count of to-dos left, and for a release pull request the count of open to-dos of the tasks it contains.
  The to-dos left (`todos_left`) are the to-dos the review records of the pull request opened as new to-dos, each once, whatever their state now, as the page of the merged pull request shows them with their state.
  A done to-do a finding opens again is counted by the pull request that first left it, not by the pull request whose review reopened it.
- `hub.core_review`, `hub.core_pull`, `hub.core_pull_task` and `hub.core_pull_decision` exist for the core repositories only.
  From the last step of the work on, `hub.pull_record` also holds rows of pull requests outside them, with repository and number in clear, and `hub.pull_record_pull` holds one row per such pull request.
  That row holds its head and its task as the device names them in clear when a session of that task creates the pull request, pushes to it or rebases it (the registrations of `github.create_pull_request`, `github.push` and `github.rebase`), and the counts of open merge blockers and to-dos left.
  It never takes them from a review, but the head from a read of GitHub, the hub's own or one of the session that gives an accepted verdict, that is newer than the row's own ([ADR-4405](adr/4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md)).

- The tables are append-only in the sense of the rule that the hub does not delete: a state changes, a row stays, and each table is registered for history, bounds and backup like every other.
- A record has at most 50 findings and a task at most 200 open to-dos.
  A review that finds more records the 50 that weigh most and says in its summary that it stopped; the pull request is not ready for a review of details in that state.
  A review record whose to-dos would bring the task past 200 open to-dos is refused with its reason, and nothing of it is stored.
- The hub stores no code: a finding names file and line, and its text is sealed.

## The Agent API

| Call | Returns | Read |
|---|---|---|
| `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (exists) | also: the stored decision, the counts, the review record of each run at the head, the newest record of each other kind | two rows by key, then at most seven rows, each the first of an index range named above |
| `GET …/pulls/{owner}/{name}/{number}/records` | the records, newest first, at most 50 per page (`limit`), of every or only the earlier heads (`heads`), and their total | the repository's organization by key, one index range for the page and at most two bounded ones for the total |
| `GET …/pulls/{owner}/{name}/{number}/notes` | the notes of tasks, newest first, at most 50 per page, with their number up to 1000 (section "The notes of tasks") | the repository and the pull request by key, then two bounded reads of one index range |
| `GET …/pulls/{owner}/{name}/{number}/todos` | the to-dos this pull request left, with their state, 50 per page | the repository's organization by key, then one index range |
| `GET /v1/orgs/{org}/records/{record}/findings` | the record and at most 50 of its findings (`limit`), by position or merge blockers first (`order`), and their total | one row by key, its repository and organization by key, then one index range |
| `GET /v1/tasks/{task}/todos` | the to-dos of a task, at most `limit` (1 to 50, 50 without one) per page, and their number over all pages (`total`) | the task's organization by key, then one index range, and the highest position of the task by the same index |
| `POST /v1/tasks/{task}/todos/{todo}/reopen` | a done or dropped to-do open again, and the task's count | the task, its count and the to-do, each by key |

- The indexes of these ranges do not name the organization, so each read first compares the organization of the row that owns the range, read by key, and reads no range of another organization: that read answers nothing after one row by key.
- The stored decision is the row of `hub.core_pull_decision` with its blockers (`blockers`), their number (`blockers_total`, kept by a trigger) and the outcome of each rule (`rules`), written by the job `evaluation.decide` behind the switch `e93_agent_db_authority`.
  While the switches `pull_decision_read` and `e93_agent_db_authority` are both on, the answer of `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` carries it as the field `decision`, read by its key in that route's one statement, with that route's contract, right `org:member` and read log `read.org.pull`.
  With either off, the answer has no `decision`: without `e93_agent_db_authority` nothing keeps the rows fresh ([ADR-1869](adr/1869-e93-agent-db-authority-implementation.md)).
  Until the decision carries the conditions of a single merge request (ADR-1869 section 3: origin, the workgroup's kept constraints, grant, freeze, scope and pin), the page words a stored `merge` as "the pull request's own rules pass", never as "can merge".
  While `records_decide` and `e93_agent_db_authority` are both on, the decision also carries the organization's freeze and the merge executor passes a request on it, while grant, scope, pin, origin and the kept constraints stay its request checks ([ADR-2363](adr/2363-the-executor-reads-the-stored-decision.md)).
- The route of the first row serves listed core repositories only (`contracts/api/pull.request.json`).
  From the last step on, the page of a pull request outside them reads its head and counts from its row of `hub.pull_record_pull` by key, returned with the first page of `…/records`, and its records, findings and to-dos through the other calls of this table; such a pull request has no stored decision.
  Findings and to-dos are rows by key and one index range each; the records are rows by key, one range for the page and at most two for their total, and on the first page also the records of the head, at most eight rows, each the first of an index range.
- The texts come through the events of the workgroup, which the browser already reads and opens.
- The first step (the record of a review, switch `pull_records`) serves the counts and the records at the head in the first row's answer (`counts`, `head_records`), the records of a pull request (`before` is the exact time, with microseconds, and the ID of the last record of the page before) and the findings of a record; the stored decision stays unserved until ADR-1869's change.
  The records and merge blockers it serves are those of the head the same answer names, the head the route's own read returned, so a count of an older head is never shown and a push between the two reads never mixes two heads.
  Every route is for members only, also for a public repository, and answers as an unknown route while the switch is off.

### Why every call stays within its maximum

The maximum is that of the endpoint ([ADR-4525](adr/4525-every-endpoint-has-its-own-maximum-response-time.md)), and its measurement that of [ADR-1191](adr/1191-every-hub-api-call-answers-within-100-ms.md).

- Every statement of a read reads by key or bounded ranges of an index named above, except the page of the earlier heads (`heads=earlier`, below), and a call has a fixed number of statements.
  No read joins more than the rows of one page.
- Two reads sort rows after they read them: the findings of a record, at most 50, by position in PostgreSQL and with `order=class` by class in the hub, and the page of the earlier heads in its worst case (below).
  The measured plans of the other pages and of the totals read their index in its order ([P-PR2360](hub-call-inventory/P-PR2360.md), [P-PR2830](hub-call-inventory/P-PR2830.md)).
- Two totals are counted when they are read: the records of a pull request ([P-PR2360](hub-call-inventory/P-PR2360.md)) and its starts of checks ([P-PR2830](hub-call-inventory/P-PR2830.md)).
  Each counts at most 10,001 rows, and on a vacuumed table it reads that many entries of an index and stops there, so its cost does not grow with the data beyond that bound.
  Near the bound, on a table not yet vacuumed, PostgreSQL may scan and sort instead: a total took at most 47.7 ms at 50,000 records in the review of #2830.
- The page of the earlier heads has at most 50 records, but it passes over the records of the current head in the range of the pull request, and no limit bounds how many these are.
  The worst case is a current head with very many records and fewer earlier ones than a page holds: PostgreSQL then reads the whole range of the pull request and sorts the few records it keeps.
  With 12,000 records at the current head, ten times the records of the busiest pull request of the timing test, the page and its total took at most 4.6 ms, and at most 47.8 ms after a restart with the page cache emptied.
  With 50,000, far above any real number, they took at most 92.2 ms, and up to 161.3 ms after such a restart ([P-PR2360](hub-call-inventory/P-PR2360.md)).
- Every other count the page shows is a column, changed in the transaction that changes what it counts; the count of a release pull request is changed by the job that transaction queues (section "Releases"), and each statement of the queue and of the job stays within the default maximum on its own ([F-PR2406](hub-call-inventory/F-PR2406.md)).
- Every write is one transaction with a fixed number of statements: the findings of a record and the to-dos they open are each one statement with several rows, bounded by the limits above.
- No call makes a GitHub request: the link line and the dispatch of checks are jobs queued in the transaction, and the decision is recomputed by the next cycle of its job.
- No call opens a sealed text: the hub cannot, and the browser does it after the answer.
- Each new call and each changed one gets its row in the [hub call inventory](hub-call-inventory.md) with its statements, and the repository's normal timing tests show that it answers within its maximum, once before the activation.
  No measurement at production's volume is needed: for the calls of this concept the owner's decision of 2026-12-23 changes section 6 of that rule ([KONZEPT.md](KONZEPT.md#regel-pull-request-records)).

## The page

`/github/:owner/:repo/pull/:number` becomes the one place that shows what the platform knows about whether a pull request can merge.

- First the decision the hub stores, with every blocker by name; a stored `merge` reads "the pull request's own rules pass", never "can merge", until the decision carries the conditions of a single merge request (section "The Agent API"); a pull request outside the core repositories has none.
- Then the reviews of the current head: run, model, passes, counts per class, and the findings, merge blockers first.
- Then the task and its to-do list, with the to-dos this pull request left marked.
- Then the checks, and the other records of the head.
- Then the earlier heads, folded, newest first: the newest ten, with a link to the page of all of them.
- Then, in a card of their own, the newest five notes of tasks and the link to all of them.
- The page reads only the Agent API, shows what the database holds, and does not move while it is read: a new record appears as a line that offers to show it.
- A pull request open at the activation whose reviews are only comments shows the one sentence of the section "What follows a record instead of a comment" until its reviews are records at its current head.
- The page compares no comment with a record and shows no agreement.

What the web client decides for the page and for the list of a task (behind `pull_records` and `task_todos`, [web specification](spec/06-web.md) sections 5.2b and 5.6b); the shapes of the answers are those of the routes' contracts:

- The summary of a review record is opened from the sealed parameters of the `review.verdict` that gave it: the browser reads the `operation.params` events of the reviewing session from the workgroup's events and takes the one whose body names the record's repository, number, head and run.
  The record names no operation, so an accepted verdict cannot be told from a refused one of the same session, head and run.
  So the page reads the session's events to their start, whatever the store already holds, and opens the text only when they hold exactly one candidate; a walk that hit its bound or failed opens none.
  An `operation_id` of the verdict in the record's answer would close this; the contract of the records does not carry it yet.
- A finding is shown by its position, class, harm and to-do; the web reads no words of a finding, which verdicts before #4476 do not hold.
- The web shows no text of a to-do of a review: the list names its finding instead, by the review run, the finding's position and its class (always a task to-do), with a link to the page of its pull request, where the record shows the finding; it never says that a text cannot be opened.
  That link is the row's only link to the page of that pull request: the origin then names the pull request without a link.
  The run comes from the hub's answer of the task's list (`review_runs`, by record); without it, from an older hub, the finding is named without the run.
- The text of a to-do is read as "How the to-do list is built" names it: a person's to-do the event `task.todo` of the task's workgroup whose `ref` is the to-do, a session's the `operation.params` of its `task.todo_add`.
  Only the writer that created the to-do counts: the author of the `task.todo` is the to-do's `created_by`, the `task.todo_add` is one of the to-do's session; of that writer's events the earliest counts, and when they carry different words the to-do has no text.
  A session's to-do is named by the operation ID of its `task.todo_add`, so the event found is its text; a person's to-do names no event, so its text opens only after the walk read the task's events to their start.
  A to-do of an order is read only from the event its creation stored, which the answer names (`text_event_id`): its `ref` the to-do, its author the to-do's `created_by` (the signing author of the creation, also the person's own agent); when that event does not open, or the answer has no `text_event_id`, the to-do has no text, never the text of another event.
  The web reader binds it in `core/records/sealed.ts` (`boundText`).
- A person who adds one in the web client seals the text, stores it through the event routes and then adds the to-do under the same ID.
- The list shows the hub's count of open to-dos of the task, never a count of the rows it loaded.
- The task's list is the canonical view: its card shows the first ten, and its full list is the sub-page `/o/:org/t/:task/todos`; the page of a pull request shows the same compact list of each linked task with the to-dos that pull request left marked.
- A page read that a write ended during is read again before it is applied, so neither the count nor an added to-do is lost.
- The stored decision is offered anew when its verdict, blockers or time of assessment change, also without a new head or record.
- A text read walks back at most three pages of the workgroup's events and stops early only once every wanted text has an authoritative reference and is held; a text not found says that it cannot be opened here, and a record's text not found is not looked for again during the sign-in.
  The browser's event store is bounded and evicts its oldest events first, so the walk keeps every event of its pages as it was read and decides from those; an event evicted before the walk took it leaves the walk incomplete, and nothing is opened that needs it.
  An event the browser could not open (its key not held yet, or not verifiable) whose clear header matches a candidate - for a review record an `operation.params` of its session and task, for a person's to-do a `task.todo` of its task, to-do and creator - makes that text uncertain: it stays unopened and is looked for again, because the event may open later.
  A session's to-do keeps its operation reference and opens with the event that operation names.
- The stored decision is shown only while its `on_head` is true.
- The page marks the to-dos a pull request left by their pull request of origin, so it needs no read of `…/pulls/{owner}/{name}/{number}/todos`.
- The earlier heads show the newest ten records by their clear facts; "Show all" leads to their list page, which reads the older ones from the hub while scrolling.

## Shapes

The tables (the to-dos in `hub.task_todo_item`), the closed lists and their storage exist (`agent_hub.records.lists`, `agent_hub.records.store`); the review record, the local CI record and their reads of the first step use them behind `pull_records`, the release record of a `github.comment` behind `pull_records` and `pull_records_release`.
A session's notice record of `github.update_issue` and `github.update_pull_request` (H3h) uses them behind `pull_records` and `pull_records_notice`, and the visual review record of a `review.verdict` behind `pull_records` and `pull_records_visual_review`.
These are the shapes the parts that build on them share; each part adds its schema to `contracts/` with its route or operation.
The built tables name a repository by its row of `hub.core_repo`, so they hold the core repositories only; the last step of the work changes that, and no index of them takes the name `hub.pull_record_pull`, which that step's table needs.

- The registration of a review record carries in clear beside the sealed parameters of `review.verdict`: repository (`owner/name`), number, head, run, the complete passes, the model number of each lane in lane order, the auto-merge class it confirms (null for none), and per finding in order its class, the harm of a merge blocker, and the to-do it finds not done when it reopens one.
  Its counts per class follow from the findings; the hub computes them.
  The auto-merge class is one of `bugfix`, `feature_off` and `tests` (`agent_hub.records.lists.AUTOMERGE_CLASSES`, the classes a pull request declares); the runner names it only toward a hub of `limits.api` 14, so a runner or hub before it stores none, and a class outside the list is a malformed registration.
  The refusals name their reason: `review_recorded` for a second review record of a run and head, `findings_limit` above 50 findings, `harm_missing` for a merge blocker without its harm, `open_todos_limit` when the task would pass 200 open to-dos; nothing is stored then.
  A Review 1 that names a model neither its session nor a direct subagent of it ran is refused with `review_model`, while the hub knows the model of each that worked ([ADR-4487](adr/4487-review-1-runs-the-implementers-agent-program.md)).
- A record in an answer: `id`, `number`, `kind`, `head_sha`, `session_id` (null for a record of the hub), `task_id`, `at`, and `review` (null for every other kind) with `run`, `passes`, `models`, `counts` by class and the auto-merge class it confirms (null for none).
  It also has `local_ci` (null for every other kind) with `base_sha`, `ran_at`, `runner_version`, `private`, `omitted`, `passed`, `counts` by result and the `jobs` in order.
  `passed` is the hub's reading of the report's own check (`agent_cli.local_ci.evaluate`): every job passed with exit code 0 within its limit, or did not apply to an omitted change set.
  A report that says the repository is not private passes as not applicable, and one without jobs passes only when it omitted them.
  A release record adds `release` (null for every other kind) with `type`, `outcome`, `findings` and `base`; the head's records of a pull request are then at most eight.
  A visual review record also names `visual` (null for every other kind, absent from an older hub) with `base_sha`, `result`, `defects`, `files` (the number of baselines) and `digest`.
- The counts of a pull request in an answer (`counts`) carry no field of agreement between a comment and a record; the field `counts.agreement` the first step served ends with the comparison (section "How a review is recorded").
- A finding in an answer: `record_id`, `position`, `class`, `harm` (only for a merge blocker), `todo_id`.
- A to-do in an answer: `id`, `task_id`, `position`, `origin`, `record_id` and `finding_position` of a review's to-do, `pull` (the pull request of origin), `session_id`, `created_by`, `created_at`, `state`, `state_at`, `done` (pull request, head, and the session or person that marked it; null unless done), `dropped_by`.
  The route names a repository by `owner/name`.
  The answer of the task's list adds `review_runs`: the run of each review record its to-dos came from, by the record's ID (#2413), and `review_texts`: the verdict that holds the words of each, with its workgroup and task (#4476).
- A change of a to-do (done, dropped, open again) and a new one name the organization and the task beside the to-do; a to-do of another task or organization is not found.
- A page holds 50 rows and the cursor of the next one: the time and ID of the last record, the position of the last to-do of a task, the ID of the last to-do a pull request left.
- The stored decision in an answer (`decision`, built, `contracts/api/pull.response.json`): null without a row, else `head_sha`, `assessed_sha`, `verdict`, `blockers`, `rule_version`, `assessed_at`, `facts_built_at`, `source_changed_at`, `on_head` and `covers`.
  `verdict` is the stored word (`merge`, `person`, `wait`, `blocked`, `unknown`, `ended`), `blockers` every code in stored order.
  `on_head` is true only when `head_sha` is the head of the same answer: it says only that the stored head is the answer's head, not how fresh the decision is; the job assesses at most 100 open pull requests per pass of 60 s, so a complete cycle can take several passes; `assessed_at` gives the time of the assessment.
  `covers` is always `pull_request_rules`: the decision covers the pull request's own rules and the hub-wide gates.
  A stored `merge` means that the pull request's own rules pass and no hub-wide gate is closed, never "can merge"; no verdict word is added or renamed.

## Order of the work

Each step is complete in itself and built behind its own switch.
Every switch stays off until the one activation turns them on together; no step is turned on alone, and nothing runs side by side with the comments.

- The record of a review: the extended `review.verdict` stores the record, and the page shows the reviews.
- The to-do list: table, operations, the list in the task and on the page, and the second condition of a finished task.
- The classes: prompts, `REVIEW.md`, the harms, the hub's writing of to-dos from a record, and the changed merge condition.
- The record decides: the hub takes reviews from records only, and the light checks start on the record.
  In the same step every device that waits for Review 1 reads the record from the hub, because nothing falls back to a comment after the activation.
- The end of the comments: no step and no switch of its own; it follows `records_decide` for every coordinated repository at once (section "What follows a record instead of a comment").
  With `records_decide` on, the comments of the subsection "When the comments end" are neither asked for nor posted nor needed; with it off, everything stays as today.
- The start of checks as a platform action and the link line, both built before the activation.
  From the activation on the hub offers the start of the comment command `/agent-ci run <head sha> <check> ...` as a platform action for a member with write rights, the same in the web, a local agent and the hosted orchestrator.
  The action does what the command does: it names the current head of an open pull request and at least one light check; a heavy check never runs in the CI, so naming one starts nothing ([ADR-4552](adr/4552-no-heavy-check-runs-in-the-ci.md)).
  It starts a check that already has a run on the head only when that run ended `error` or `cancelled`, unless the start is a member's rerun (`rerun`), which runs the checks it names again whatever their end was ([ADR-889](adr/889-one-ci-start-rule.md), addendum of 2026-12-29).
  On an ordinary head every check it starts still waits for the Review 1 of the head, which is then the record.
  Only an admin's explicit start (`past_review`) passes over a missing Review 1, for exactly the checks it orders of exactly that head and audited as such ([ADR-4463](adr/4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md)).
  An admin's local agent and hosted orchestrator may give that start on the admin's order, and a session never does.
  An admin of the organization starts checks in every workgroup of it that is not archived.
  The action serves a pull request outside the core repositories from its row as well, in the workgroup whose session created it, else in that of the row's task (`other_workgroup` in another one).
  While the hub knows no creating session, an admin of the organization starts them in the workgroup they name, and the CI controller compares it with the one that bears the run.
  The head of a configured release rule, also `develop` -> `staging`, counts as reviewed from its acceptance, so its checks wait for no Review 1.
  On a draft without `ci` a release head starts no check by itself, and there the action still starts the light checks it names.
  The comment command keeps working until the activation.
  The link line comes in two steps.
  First the runner's write and the rule for pull request texts (pull request #2279).
  Then the hub's job for pull requests opened or edited on GitHub (pull request #2319, `agent_hub.pulls.page_link`), which follows in this step after #2279 was merged.
  It reads the current text right before it writes and writes exactly that text with the line first (`put_first`) once; a request without a decision is tried again with a fresh read, a bounded number of times.
  Its one gap is accepted: an edit of a person between the read and the write is overwritten, and GitHub keeps the earlier text in the edit history of the description.
- The other kinds of record follow the review, one kind at a time, each behind its own switch and all of them built before the activation.
  The kinds `closing` and `notice` are built behind `pull_records_closing` and `pull_records_notice` and end their comments with `records_decide`, without a comparison (section "Closing and notice records").
- All other repositories, after the activation: the hub keeps repository and number in clear for every pull request a task creates, pushes to or rebases through the platform, from the registrations of `github.create_pull_request`, `github.push` and `github.rebase`.
  It keeps them in a row of its own per pull request (`hub.pull_record_pull`), because `hub.core_pull`, `hub.core_pull_task` and the route `GET …/pulls/{owner}/{name}/{number}` serve the core repositories only.
  That row holds its head and its task as the device names them in clear when a session of that task creates the pull request, pushes to it or rebases it (the registrations of `github.create_pull_request`, `github.push` and `github.rebase`), and the counts of open merge blockers and to-dos left.
  It never takes them from a review, but the head from a read of GitHub, the hub's own or one of the session that gives an accepted verdict, that is newer than the row's own ([ADR-4405](adr/4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md)).
  It records them like those of the core repositories.
  Their workflows run on their own triggers, and a person marks such a pull request ready and merges it (section "Light checks, Ready and the prompts outside the core repositories").
  The owner decided that this step goes on first without the hub's own access to those repositories; that access follows later behind a switch of its own.
  In a repository whose workflows still read review comments, the light checks start on the comment, as today, until the hub decides CI there.
  This step switches hard as well, with its one switch `pull_records_all_repositories`, and nothing compares a comment with a record.
  It ends the comments only of a repository whose workflows read no review comment; a repository whose workflows still read one stays wholly on comments, with no record stored, until the hub decides CI there.
  Such a repository is told apart by the organization's list of core repositories: a repository listed there for the overview only keeps its comments, gets no row and its review is no record, while a repository that is not listed at all gets the row.
  The row is keyed by organization, repository and number, so a public repository's records stay visible to the members of the organization only.
  The hub tells every device in its answer of the core repositories that it keeps these rows, and a device names the head only then and only for a creation or push it knows the head of; a push without an open pull request names none and fills no row.
  The row moves only to a later registration or a later read of GitHub, and at a new head its count of open merge blockers is that of the review records of the new head.
  This step lands in two pull requests: the first builds the rows, the records, their routes and the to-dos, and the second (#2399) builds the prompts of the sessions; the light checks on the record and Ready from the record wait for the hub's own access to those repositories (section "Light checks, Ready and the prompts outside the core repositories").
  #2399 is merged, and the owner decided that the switch `pull_records_all_repositories` goes on without waiting for the hub's own access to those repositories.
  With the switch on a review of such a pull request is stored as a record.
  Without a row it is accepted without a record as `not_core` and stays a comment.
  From a session of another task than the row's and of no admin it is accepted without a record as `other_task`; while the records decide, no comment takes that record's place.
  At another head than a later read of the hub named it is refused as `stale_head`, at one no read has named as `head_not_seen`, at a head whose last read by the hub found no changed file as `no_change_yet`, and a second one of the same run as `review_recorded`.
  A `task_todo` finding of such a record opens a to-do of the row's task while `finding_classes` and `task_todos` are on (section "What a review does with the list").
  A to-do of the row's task is done by such a pull request at the row's head, and the to-do names the row; once the pull request is merged, so is one of another task that came from a pull request of the same repository or from none.
  It is merged when a read of the hub says so (`hub.pull_record_pull`, or `hub.pr_link_pull` whatever key of the workgroup the link was made with), or when a device reported that merge for the link of its newest registration, whatever name or mark a member gave the link; an outcome only the hub booked on the link proves nothing, and until one of these is known the to-do of another task stays open.
  The first page of the records of the pull request names the row with its head and counts and the records of that head, wherever they lie in the history, and its findings and to-dos come through the same calls as those of a core repository.
  With the switch off a pull request outside the core repositories behaves as before, and its routes answer as for an unknown pull request.

Switches in `src/agent_hub/features.json`: `pull_records`, `task_todos`, `finding_classes`, `records_decide`, `pull_decision_read`, `ci_start_action` (the start of light checks as a platform action), `pull_page_link`, one per kind of record other than `review` (`pull_records_visual_review` for the kind `visual_review`, section "The visual review as a record"), and `pull_records_all_repositories`.
Behind those, `pull_records_outside_hub` lets the hub act outside the core repositories (section "The hub acts outside the core repositories").
No switch ends the comments of one repository.

### Light checks, Ready and the prompts outside the core repositories

The second pull request of the step "All other repositories" (#2399) builds the prompts of the sessions alone.
Everything below acts only while `pull_records_all_repositories` is on, for a pull request with a row of `hub.pull_record_pull`; with the switch off such a pull request behaves as before.

- The prompts: while the switch is on, the session rules and the coordinator's hand-back of such a pull request ask for the review record of `review.verdict` and for no review comment.
  The session rules state it by the switch, as they state the records of the core repositories by theirs.
- Light checks the platform starts from the Review 1 record, and Ready from the records, need the hub's own access to such a repository: the organization's App installed there, and the central synchronizer reading it.
  Today the hub keeps no facts of such a repository beyond the row, and its App writes to none of them.
  No device stands in for that access: the start of gate workflows and Ready are coordination and run on the hub ([KONZEPT E-88](KONZEPT.md#e-88)), and no device calls the GitHub API itself, since only the central synchronizer reads GitHub ([KONZEPT E-93](KONZEPT.md#e-93)).
  The owner decided that the step goes first without that access: the workflows of such a repository run on their own triggers, and `draft` false of such a pull request stays refused with `not_coordinated`, so a person marks it ready, as before.
  The hub's own read and Ready of such a pull request are built behind the switch `pull_records_outside_hub` (section "The hub acts outside the core repositories"); while it is off, everything of this point holds as written.
  Its merge is a person's as well: the hub's merge refuses such a pull request, so the session rules and the hand-back ask for no `github.merge` and no Ready there, and for a review comment only where the platform stored no record.
  The comments end only in a repository whose workflows read no review comment, so no check there waits for a comment.
  A repository whose own workflows still read review comments is listed for the overview only and stays wholly on comments, as above.
- The full suite and the label `ci` follow the Review 1 record (#2433, a person's decision): the device's read of the review facts of a head (`GET /v1/device/core-reviews/{owner}/{name}/{head}`, `agent_hub.pulls.device_reviews`) answers such a pull request from its row while `records_decide` is on as well, as it answers a pull request of a core repository.
  A defect-free Review 1 record at the row's head counts as the Review 1 comment counts for a core pull request, so `agent a38 run` and `agent a38 job` start and the label `ci` may be added; a record at another head counts for nothing.
  The read stays a read of the hub: the device reads no GitHub for it ([KONZEPT E-93](KONZEPT.md#e-93)), and the device's messages name `review.verdict` there, never a comment.
  Only the rows of the asking task's organization count; the read names no task.
  A device of several organizations - a pool device, whose CI controller asks for the pull request and not for a task - reads the rows of all of them: they count only while they all belong to one organization, the one that keeps the pull request, and none of the device's organizations lists the repository; else the comments decide (#2629).
  A pull request without a row, a head that is the current head of no row, or a repository the organization lists keeps the answer of today, and the comments decide for it.
  With the switch off the answer stays exactly as before.
- #2399 is merged, and the owner decided that the step goes first without the hub's own access to such repositories; the hub's own way, the light checks from the Review 1 record and Ready from the records, follows later behind a switch of its own.

### The hub acts outside the core repositories

#2531 builds the first part of the hub's own access to the repositories outside the core list, behind the switch `pull_records_outside_hub`.
The owner decided on 2026-12-31 that the hub acts in every repository it can reach, in every environment, with the author rules, the release bases and the holds below unchanged.
`src/agent_hub/features.json` states in which environment the switch is on.
It acts only together with `pull_records` and `pull_records_all_repositories`; with any of the three off, every statement, answer and job stays as before.
No device reads or writes GitHub for it: the hub reads in the background and writes itself ([KONZEPT E-88](KONZEPT.md#e-88), [KONZEPT E-93](KONZEPT.md#e-93)).

- Scope: the rows of `hub.pull_record_pull` of the organization the hub's existing installation belongs to, in a repository that installation reaches as GitHub last reported it (`github_access.Scope.reaches`) and that the organization does not list.
  A repository listed for the overview only keeps its comments and is never read or written here, as above.
  The repositories of the further installations the organization named count as reached as well ([ADR-2842](adr/2842-the-hub-acts-through-further-installations-of-its-app.md)).
- The read: at the end of each pass of the reader `pulls.read`, the hub reads at most five due rows, the oldest read first (`agent_hub.records.outside_read`, one GraphQL query each).
  A row is due while it is open or not read yet, or got a new head since its last read, and its last read is older than a minute.
  A row in a repository the installation does not reach, or one the organization lists, is not read: its state becomes `out_of_scope`, and it is due again at a new head and every half hour.
  A closed row is read again every half hour too, so a pull request that reopens or a repository the installation reaches since is seen; such a row is never busy, and after a week without a change it is read only once it changes again (migration `20261224133446_pull_record_pull_recheck`).
  A merged row is read again after a change, and every minute while a merge request of the hub waits for the merge commit no read named yet, for at most half an hour after the row last changed.
  Ready of a pull request of another organization than the installation's, or in a repository the installation does not reach, is refused with that reason (`other_organization`, `repository_not_reached`, #5865).
  The read budget (#2549): each read names the time of the next one (`read_due_at`), a minute while the row is busy and half an hour otherwise.
  A row is busy while a Ready or a start of its light checks waits, while a build of its head waits for the merge without a hold (#2598), or while its head, its review records or the facts the hub read changed within the last half hour.
  A change after the last read (a new head, a review record, a Ready or a start of the light checks marked on it) makes the row due a minute after that read, however long its quiet time is.
  While the checks of the head are pending and the row is not busy, the next read is five minutes away, so green checks are seen within five minutes.
  These intervals are only the safety net, since events order a read as well (#5865): the row is due for the reader's next pass, never sooner than a minute after its last read.
  One is a check run or commit status GitHub's webhook names as ended at the row's head, unless the last read found the checks green already (`outside_merge.CHECK_ENDED`); one that ends while a read runs is followed by another read a minute later.
  The other is a finished draft that lacks nothing but a fresh read when the hub looks at it, for example after a person took an `off` back (`outside_own.unread`); a draft that stays one for another reason orders no read.
  A refusal of Ready that a newer read may change (`facts_unavailable`, `not_open`, `draft_hold`, `earlier_open`, `no_change_yet`, the checks, the mergeability or the guard) makes the row due for the reader's next pass, never sooner than a minute after its last read.
  The hub reads at most 360 pull requests outside the core repositories in any hour (`outside_read.HOUR_MAX`), whatever their number, the oldest read first.
  That budget is kept in the memory of each hub process, so it bounds the one reader of one process and starts empty after a restart.
  The read takes the reader's own client role and shares the reader's one rate guard of the installation, so a hold of either holds both and the reader's state names it (#2549).
  The read keeps on the row the state, the node ID, the head GitHub names, the draft state, the state of the checks of that head, whether GitHub can merge it, whether the trusted `.github/pr-guard.json` lets the A38 guard set Ready, and a person's draft hold (migration `20261224101011_pull_record_pull_hub`).
  It also keeps the numbers of the earlier pull requests the line `Merge order` of its text names, only while there is one ([ADR-695](adr/695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-25).
  It names a head that changes no file against its base (`no_change_yet`), only where it does and GitHub has computed the merge state (addendum of 2026-12-29); such a head is neither marked ready nor merged.
  A wait for a person the hub keeps and such an earlier pull request hold Ready and the merge as in the core repositories; an earlier pull request holds while the hub keeps a row of it that is open.
  It keeps the bases `auto_merge.bases` of the trusted file names (`bases`), which the hub's own Ready asks (#5865).
  The read keeps no title, text, comment or file content, and it reads nothing sealed.
- A pull request without a row (#5865): a device names the head of a created pull request when its task pushed, rebased or created the branch through the platform.
  A runner before #5865 named none for a branch that was only created, so the hub kept no row of such a pull request.
  After its own reads the reader looks for the pull requests a task created within the last 30 days that a device named and that have no row (`agent_hub.records.outside_missing`), and reads at most one per pass within the same hour's budget.
  The registration of such a creation makes the next pass look for it after its commit (`agent_hub.records.outside_created`); a look every ten minutes is the safety net.
  A repository's name and a number do not prove which pull request the task created, since GitHub gives the name of a deleted, renamed or transferred repository to another one.
  So the registration keeps GitHub's ID of the created pull request (`hub.pull_record_created`, migration `20270102193000_pull_record_check`).
  The row is made only when GitHub's answer names that ID in a repository that still has the name, and when the hub knows of no repository that took the name since (`covered_repo.name_taken_at`).
  A creation without that proof, also one registered before this was kept or by a device that names no ID, gets no row.
  A proven open one gets its row with the head GitHub names and the workgroup, the task and the time of its creation, as its registration would have written it; a later registration still wins, and no existing row changes.
- Ready: check H3e decides `draft` false of such a pull request from its row, the Review 1 and Review 2 record of the row's head and the hub's read of that head, not older than three minutes (`agent_hub.records.outside_ready`), instead of `not_coordinated`.
  Without such a row the check says why (#5865): `other_organization` where the hub's installation acts for another organization, and `repository_not_reached` where that installation does not reach the repository, both from memory without a statement (#2549).
  It is `overview_only` for a repository the organization lists for the overview only, and `no_record` where no registration named the pull request with its head.
  The sentence of the runner names the step an admin can take: install the App or add the repository, name a further installation, or take the repository off the overview list.
  `not_coordinated` stays the answer while a switch is off.
  While GitHub has not answered yet which repositories the installation reaches, right after a start of the hub, no Ready is refused for that: it is accepted, and the writer waits for the answer and then decides.
  A Ready that lacks nothing but a fresh read is accepted as well (#5865, `outside_ready.unread`): its mark makes the row busy and due, and the writer waits for the read, asks everything again and only then writes.
  So a Ready asked on a quiet row is carried out with the next read; one that got none within an hour ends `expired`.
  The reasons, in their order: `not_own`, `guard_sets_ready`, `facts_unavailable`, `not_open`, `stale_head`, `draft_hold`, `waits_for`, `earlier_open`, `no_change_yet`, `review1_missing`, `review2_defects`, `review2_missing`, `merge_blockers`, `no_checks`, `checks_not_green`, `conflict`, `mergeability_unknown`, then `hub_writer_unavailable`.
  `no_checks` (#2549): GitHub names no check run and no status at the head at all.
  A missing check is never counted as green, so the hub neither marks such a pull request ready nor merges it; a person marks Ready and merges, as before, and the device's sentence says so.
  The Review 2 model is no condition there, since the hub reads no approval policy of such a repository.
  An accepted Ready marks the row once per operation and answers `{accepted: true}`; the job `records.outside_write` then marks it ready with the organization's writer, outside every request, and puts it back to draft at once when GitHub marked a newer head.
- The hub's own Ready (#5865): the hub takes a finished draft out of draft by itself, without a session or a person asking for it, as `readying.ordered` does for a core pull request (`agent_hub.records.outside_own`, migration `20270102150000_pull_record_pull_drafts`).
  Each pass of the job `records.outside_write` first looks for such drafts and marks them as check H3e marks a session's Ready, and the same pass carries the mark out with the same claim, comparison and way back to draft.
  A stored read, a review record, a check and a change of a link or a role wake the job after their commit (`outside_hold.wake_ready`); its timer of ten seconds is the safety net.
  Nothing is decided on a read older than three minutes: a draft that lacks nothing else orders the next read, and that read wakes the job, which then decides.
  Green checks of a read count no more once GitHub's delivery names a check or a workflow at the head that started or did not succeed, or once the hub was asked to start the light checks there (`agent_hub.records.outside_checks.STALE`).
  The delivery writes that in its own transaction (`hub.pull_record_check`, migration `20270102193000_pull_record_check`) and orders the next read; only a read that began after it can name the checks green again.
  A session's Ready is refused `checks_not_green` until then, and the writer asks the same right before its claim.
  A draft is taken only while everything a session's Ready needs holds for no account, so any person's draft hold stands, and the repository's guard does not set Ready itself.
  Its base is one of `auto_merge.bases` of the trusted `.github/pr-guard.json` (`develop` where the file names none or the repository has none), never `main`, `master`, `staging` or another release base, and its head is a branch of the repository itself outside the release path.
  The author rule of the merge holds (`admins.OUTSIDE`), and no link of the pull request is set `off`.
  The writer asks all of it again right before its write.
  A protected path is not known here, since the read names no files: such a pull request leaves draft, and the merge then holds it for a person.
  Each head gets one such Ready, and at most three in a row (`outside_own.MAX_ATTEMPTS`) where one ended `expired`, `stale`, `unwritten` or with a refusal that passes by itself, each after a longer wait; one GitHub carried out and a lasting refusal are final for the head.
  The operation of such a Ready is made from the row, the head and the attempt, so the row itself tells it from a session's.
- The writer: the hub's start registers a Ready-only writer for the organization of the installation (`agent_hub.prflow.ready_writer`), through the role `coordinator` and its operation `pull.lifecycle` of the one App of DFX Agent.
  It writes only Ready and the way back to draft, with the node ID of the hub's own read, and refuses every other write.
  The same registration lets the hub's own Ready of the core repositories write (`agent_hub.prflow.ready`), which no writer reached before; it is behind the same switch.
  While the switch `hub_pr_live` is on, the start registers the full writer instead (`agent_hub.prflow.full_writer`, #2801), which writes Ready and the way back to draft alike and also carries out the other writes of `prflow.live`.
  Which switches register it is a predicate of the caller (`register`, keyword `wanted`); the hub's start passes `ready_writer.wanted`: `pull_records_outside_hub` as above, or the hub's own merge (switch `hub_self_merge`).
  The other conditions hold for every predicate.
- The writer's outcomes (#2549): a Ready whose fresh read names the pull request out of draft already is `stale` at once, with no write, since someone else marked it ready.
  A Ready GitHub answered without the head it marked is `unconfirmed`: the first read that started after it turns it into `compare`, and the writer decides it once from that read, as `prflow.ready` compares such an answer with the reader's head.
  The decided head out of draft is `done`, a draft is `unwritten`, and a newer head out of draft is put back to draft at once only when the hub's own App took it out of draft last (`reverted`); one a person or another app took out of draft is `stale`, since the hub never undoes someone else's Ready.
  An error of the write the writer does not name is `unconfirmed` as well and compared with the next read, since it may come after the write.
  A later Ready of a session never replaces a Ready the writer has not settled (`claimed`, `unconfirmed`, `compare`, `reverting`): one at the same head counts as accepted, one at another head is refused `facts_unavailable` until the earlier one is settled.
  Right after a start of the hub, before GitHub named the repositories the installation reaches, the writer and the start of the light checks wait instead of deciding on an empty scope.
  A claim a stopped hub left without an outcome is settled fifteen minutes after the row's last change: a claimed Ready becomes `unconfirmed` and is compared with the next read, a way back to draft `revert_failed`, and a claimed start of the light checks `unsettled`.
- The light checks (#2549): a Review 1 record without a merge blocker at the row's head marks the row in the record's transaction, once per head (`agent_hub.records.outside_light`, migration `20261224111500_pull_record_pull_light`).
  The job `records.outside_light` then dispatches each workflow of `lifecycle.light_workflows` of the trusted `.github/pr-guard.json` on the head branch with the inputs `head` and `pr`, through the role `coordinator` and its operation `actions.dispatch`, at most once per head.
  It waits for the first read of the row, for a read of that head not older than three minutes and for the provider of the row's organization; it records `stale`, `expired`, `no_branch` (a fork's branch), `no_change_yet`, `no_light_workflows` or `platform_ci` without a dispatch, and GitHub's refusal as `refused:<code>`.
  The read keeps for it the head branch of the repository itself and the paths of `lifecycle.light_workflows`, at most ten.
  A repository whose trusted file names no light workflows keeps running its workflows on their own triggers.
- A write that is refused (#4756), for example in a repository the App may only read: the hub does not send it again at that head by itself.
  The page of the pull request names it instead of a hold of the merge: `ready_refused` for a refused Ready while the pull request is a draft, `light_refused` for a refused start of the light checks while its checks are not green.
  A person does that one step, and the page names who merges afterwards as for every other hold (`outside_merge.merger_at`): the hub where it may merge the head by itself.
  It is audited once per write as `pr.merge_held` with the reason `ready_refused:<code>` or `light_refused:<code>` (`outside_write.settle`), for the pull request and task the write was claimed for, also when the row meanwhile waits for another write.
  A refused way back to draft is no refused Ready: it is audited as `revert_refused:<code>`, after the Ready and after the comparison alike, and the page does not name it.
- What an admin must grant before the switch is turned on: the App's installation on those repositories (selected repositories, or all of the account), with `pull_requests` and `contents` write for `pull.lifecycle` and `actions` write for `actions.dispatch` as `dfx_app.json` names them, and `AGENT_HUB_CORE_REPOS_ORG` with the one App configured for the hub.
  The hub checks the switches, the configuration, the provider's tenant and that the installation reaches the repository; GitHub alone checks that the installation holds the write permissions.
- The merge (#2558): the hub's one merge executor merges such a pull request on the rule and the conditions of a core pull request, never on a list of its own (`agent_hub.records.outside_merge`, migration `20261224121328_pull_record_pull_merge`), and only while the merge executor runs (`merge_executor`).
  The facts: at the end of each pass the reader builds the facts of auto-merge of at most one row whose read names it open, no draft, its checks green and GitHub able to merge it, with a Review 1 and a Review 2 record of its head without a merge blocker.
  It builds them with the builder of the core repositories (`hubfacts.build` with `merge_inputs.with_inputs`, rows H-14 to H-56 and note 16 of the hub's request inventory) over the reader's client, so the reader's one rate guard holds it as well.
  It builds at most 30 rows in any hour (`outside_merge.HOUR_MAX`), a row never built first, then the oldest build, and keeps the build, or why there is none, on the row.
  It builds a row again once the row changed, or once the build is older than ten minutes while the build is not held for good (#2598).
  A head whose merge request waits, runs or merged is not built again for its age; once that request ended without the merge it is, until its build passes and is held for good as `held:asked`, since the hub asks once per head and a person merges it then (#3178).
  Held for good are such a head, a release base, a merge only a person gives and a pair of branches off the profile's path (`held:release_base`, `held:person`, `held:stage`), since none of them changes while the head and the read stay (#2687), and so is a wait for a person (`held:waits_for`), until a person ends it on agent.dfx.swiss.
  A row held for an earlier pull request (`held:earlier_open`) is built again for its age only once that pull request is no longer open.
  A row held because its head changes no file (`held:no_change_yet`) is built again once the hub's read counts a changed file.
  The hub asks for the merge only of a pull request a task of an admin of the organization created ([ADR-695](adr/695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-26); every other one is kept `held:not_admin` for a person and is built again for its age only once its person is an admin.
  The exemption of a merge owner of the organization (addendum of 2026-12-28) reaches no pull request outside the core repositories (`owners.OUTSIDE` is always false): the hub keeps no record of the heads a branch had there, so it cannot prove that nobody else committed below a head.
  Such a pull request is judged as every other one: it needs an admin's task, and a protected path and a fork wait for a person.
  A pull request that changes rules documents and other files is held `held:rules_mixed`, and one that changes rules documents alone `held:rules_release` ([ADR-4767](adr/4767-rules-documents-change-alone-and-with-an-admins-release.md)): the hub keeps no right of an account in these repositories, so an admin of the repository merges it with their own account.
  A pull request here that no platform task created has no row of the hub, so the owner's decision cannot reach it: a person merges it.
  The creating task comes from the rows its session wrote (`hub.pr_link_pull`, `hub.pr_involvement`), so a pull request without such a row is no admin's.
  A name a member gave a link by hand (`agent-platform pr name`) alone does not prove it either: at least one of these rows must be named by a device.
  A row the installation no longer reaches, or one the organization lists, is kept `out_of_scope` without a call to GitHub and spends none of the hour's builds.
  The assessment: `assess.assess` judges the kept build as for a core pull request, with Review 1 and Review 2 from the review records of the row's head and the merge blockers of those records.
  The records stand in for the A38 guard only in a repository without it: where the hub's read finds no trusted `.github/pr-guard.json` on the default branch, a head without a guard status counts the gate's approval (`guard_source` `approval`), and a repository with the file, or whose file does not read, waits for its guard's status (#2598).
  Without the file the profile of the trusted state would be `undeclared`, or `main_direct` on a default branch `main`, and no head a feature, so the hub would never ask for the merge there.
  So where the build found no file and the hub's newest read agrees, the assessment takes the profile the records stand in for (`outside_merge.stand_in`, #2687): a feature branch is a feature, the rules of auto-merge admit only an allowed base (`develop` without the file), and a branch of the release path or a release base never is.
  A file that exists but does not read or judge, or a read that cannot tell whether the file exists, keeps the profile of the trusted state, so the head waits (`held:stage`).
  The assessments of the core repositories and of a person's order never take that profile.
  Its conditions are those of the hub's own merge (`Conditions.self_merge`, switch `hub_self_merge`, #2550) once #2550 is on the base branch, and none of a link before it.
  A head in no class therefore waits for a person until #2550 lifts the class.
  Unlike a core pull request, an auto-merge class a pull request declares is never confirmed by its records outside the core repositories, so the assessment is that of a core pull request without a confirmed class, not exactly the same.
  A head without any check fails the rule `checks` and is named `no_checks`: nothing is green without a check, so the hub never asks for its merge.
  Only green checks start a build, so for such a head the hub's read itself keeps `held:no_checks` on the row, without a build and without a further call to GitHub, once the head is open, mergeable and reviewed without a merge blocker (`outside_merge.unchecked`, #5207).
  A draft is held so as well (#5865), since the hub would take it out of draft by itself otherwise; it stays a draft, and one a person holds keeps no such reason.
  The page names that reason right after the read, and a read that finds a check or a person's hold of the draft takes it back, also while GitHub still computes the mergeability.
  Where a review record is what finished the head, the page names it right after that record: each record, also one carried over, wakes the job `records.outside_follow` after its commit, which holds such a head from the hub's newest read (`outside_merge.finished_later`, #5294).
  A record that names a merge blocker ends that hold the same way, also after a read that failed (#5393).
  The first check run or commit status GitHub's webhook names at such a head ends it at once as well: the same job writes the checks of the row as `pending`, and the next read, due within a minute, names how they end (`outside_checks`, `outside_merge.appeared`, #5393).
  Where the newest read failed or could not tell the checks, that check ends the hold alone (`outside_merge.CHECK_TOLD`).
  A read that began before that check and ends after it may show the hold again until that next read.
  A start of the light checks by the hub after its last read ends the hold too, until the next read, and no head is held while a start is being sent (`outside_merge._STARTED`).
  One sent before that read began says nothing any more, whatever else changes the row.
  Where a read and the sending of a start overlap, the read says nothing of its checks, whichever of the two is written first: `light_at` of the start becomes the later time of both (`outside_light.OUTCOME`, `outside_read.WRITE`, #5598).
  A read that began after the start was sent but is written before its outcome says nothing of them either, because the outcome takes the time of whatever read the row keeps by then.
  The request: the job `records.outside_merge` asks the merge executor once per head (`requests.enqueue_automatic`, origin `records_outside`) when the installation reaches the repository, the organization does not list it, its base is no release base (`main`, `master`, `staging`), the newest read names the build's base and the verdict is `merge`.
  Otherwise the row keeps why (`held:<reason>`) until its next build.
  An auto-merge `off` of any link of the pull request holds the merge as in the core repositories (#4723): of every task, session, workgroup and key epoch, except a link booked `merged` (`requests.OUTSIDE_OFF`).
  The links are found by their names (`hub.pr_link_pull`).
  A link tied to another core pull request by what its task did there is that one's, whatever its name says (`requests.tie_allows`), so its `off` holds only there.
  That tie is the pull request the setting row of the link keeps (#5441), else an involvement row of the link or, without one, its watch row while its task worked on the pull request (#5367).
  One tied to this very pull request, from when the organization listed the repository, holds it also without a name or with another one.
  An `off` of a link without a name holds as well while that link is marked same as a named one or as one tied to this pull request (#4999), or belongs to a task the hub knows worked on the pull request, since the hub cannot tell which pull request it is.
  Once its watch row ties it to another pull request it is that one's alone, and the hold here ends (#5441).
  Such a task is the row's, the one of a named link, one in a working role under a named link (created, adopted, pushed, rebased, resolved its conflicts, or asked by a person, `requests.OWNING_ROLES`), or one that gave a record of it.
  Once the organization lists the repository, only the named links of the old row count beside the core pull request's own.
  Once nothing else is open the row is held `held:opt_out` and a person can still merge it.
  That hold ends with the last such `off`: in the transaction of the setting that takes it back, else right after the change by the job `records.outside_follow`, also while the pull request is not ready for its merge (`requests.RELEASE`, at most 50 pull requests in one transaction).
  Whoever changed a name, a mark, an outcome or the tasks of a link, or removed it, wakes that job after the commit (`outside_hold.wake`), and it goes on until nothing is left.
  So do a device's report that names another pull request for a link and a delivery or a read whose title ties a pull request to a task (#5441).
  The open page hears of it at once, and no build of the hour's budget is needed.
  A head the hub asked for before turns `held:asked` then, since the hub asks once per head and a person merges it.
  A person's `on` or `inherit` of a link takes back the `off` of the other links named as the same pull request, tied to it or marked same in the workgroup, also when the link itself has no name.
  Where the names of links marked same contradict each other, or the hub's own records tie one of them to another pull request or several of them to different ones, a link without a name is no pull request for certain, so its setting reaches no other link (`requests.LINK_PULL`).
  While no link of such a group has a name, their common tie to a pull request of a repository the organization took off its list names it.
  Every link of the pull request shows an `off` that holds through names, ties or marks as its own setting.
  It leaves the `off` of a link without a name that only shares the task: a person sets that link itself, or names it first (`agent-platform pr name`).
  The merge executor asks the same again right before every send of its write, also after it renewed its token, and refuses with `opt_out`; the hub asks once per head, so a person merges that head then.
  The page of the pull request shows that reason and who can merge it: a person, or the hub once nothing is open any more (`hold` of the first page of its records).
  The row keeps that hold as the page shows it: a trigger derives it in the write that changes it (migration `20261231183000_pull_record_pull_hold`, #4788), and the read of the page only selects it.
  Only a read of GitHub that names the row's head counts; one that failed or names another head changes no hold while its cause stands.
  Right after the commit of a write that changed a hold the hub sends the live frame `pulls` (`agent_hub.records.outside_hold`), and an open page shows the new hold at once, without a click.
  The reason names the first open condition and does not say who merges in the end (`outside_merge.merger`): a person does for a release base, a head the hub asked for before, a pull request the hub cannot confirm as an admin's, one in no class while the class counts, a pair of branches off the profile's path, a fork, a base outside `auto_merge.bases` and a protected path, whatever else is open.
  A head without any check has no build, so the page cannot tell a protected path or, with a trusted guard file, a base outside `auto_merge.bases` there: it names the hub until green checks bring the build, which names the person (#5393).
  A person also does while a link of the pull request is set `off`.
  Who can merge follows the settings and the roles (#4956): the setting of a link and the entry that makes another person an admin, or takes that role, write it again in their own transaction for at most 50 held pull requests, and the open page hears of it at once.
  A setting that ends holds writes only these, and the job does the rest.
  The job `records.outside_follow` writes what is left and what a name, a mark or a merged link changed right after it (`agent_hub.records.outside_follow.settle`); every setting and every change of the admins wakes it as well, also when it moved no hold itself.
  No statement waits for a row another transaction holds: the job looks again after 0.1 to 0.8 seconds until nothing is left (#4999, `outside_follow.LEFT`, `outside_merge.RETRIES`).
  A row whose write failed asks for the next pass after the same waits, at most four times, whatever other rows or its own locks did before; then it asks for none until it was written and waits for the timed pass (#5711).
  That bounds what the row asks for, not how often it is tried: every pass tries every row, so a failing one is tried again with each pass that a locked row or a wake begins.
  Its timed pass every ten seconds is only the safety net: a row that it alone finds behind, whether it writes it, finds it locked or fails to write it, was announced by nobody and is logged as a defect of the event path (`outside_merge.LOST`), except in the first pass of a process, which takes over what changed while the hub was stopped.
  A pass that only looks again for a locked or failed row counts as a timed one for every other row (#5711).
  A wake within two seconds after that pass (`outside_merge.WAKE_SECONDS`) may belong to such a row or to another change, so the line then says that it is in doubt (`outside_merge.IN_DOUBT`); a later one belongs to another change.
  Without a wake the row is judged only once these two seconds are over, by the next pass then.
  The pass that finds the row logs it at once as well (`outside_merge.SEEN`), a row it writes before that transaction commits; so a restart of the hub or a failure later in the pass loses no row it wrote, and after a restart that line stands without a second one.
  A row counts once per transaction that writes it, also when one change ended its hold and changed who can merge it.
  A pass that lists a repository or takes it off the list wakes the job too, because that decides which `off` counts (`agent_hub.pulls.sync`).
  The hold `held:not_admin` ends the same way once the person is an admin or a merge owner, without a build and also while the pull request is not ready (`outside_follow.ADMIT`).
  A hold from before these two parts were kept apart is judged again once from the facts of its row, without a read of GitHub (`outside_merge.judge_again`, migration `20270101062000_pull_record_pull_judged_again`); one of a pull request closed at the upgrade once it is reopened.
  A hold that is not shown, as of a closed pull request, does not follow; the write that shows it again wakes the job (`outside_hold.announced`).
  Each hold is audited `pr.merge_held {number, reason, merged_by}` on the row, in its workgroup and task: once while the next builds find the same reason again.
  The transaction that keeps a build writes that reason already, so the status of a resting task never loses it between two builds (#3178); while a request of the head lives nothing is held, and the executor judges the build itself.
  A fork, a base outside `auto_merge.bases` and a protected path keep only the hub from merging, so each is named only while nothing else is open.
  A release base is likewise named only once no condition is open that a person's merge waits for as well: a wait for a person the hub keeps, an earlier pull request, a draft hold, the checks, the migrations, the mergeability, requested changes and the text (`contract.OPEN_TO_A_PERSON`, #3178).
  The read keeps the base of the pull request (`baseRefName`) for it (#2598): a pull request retargeted after its build is held `base_moved`, `release_base` for a release base, and `base_unread` while the read names no base.
  While a build of its head waits without a hold, the read counts the row busy, so a retarget is seen within a minute.
  The executor claims, revalidates, assesses and writes such a request as any other: its pull request's facts are the row (`requests.OUTSIDE_PULL`), none once the organization lists the repository, coordinated or for the overview, as every module outside the core decides it (`outside.listed`), and its assessor judges it on the row's build after the workgroup's kept criteria.
  The row's base is that of the build only while the hub's newest read names the same base, so a retarget after the request is refused `base_mismatch` when the executor revalidates it (#2598).
  It writes with the writer of the shared provider, which admits such a repository only while the switch acts; with an installation token per organization the provider refuses a repository outside the organization's scope, so nothing merges there.
  The merge takes the role `writer` and its operation `merge` (`contents` and `pull_requests` write), which an admin grants for the Ready already; nothing more is granted.
  Never into `main`, `staging` or a release base: `enqueue_automatic` refuses those for every automatic origin.
  Outside the core list the job also holds a base `master` as `release_base`, so a base `main`, `master` or `staging` always stays with a person (`outside_merge.released`, #2687).
- The session rules (#2665, contract change [OUTSIDE-HUB-RULES](../../contracts/changes/OUTSIDE-HUB-RULES.md)) state this by the switch while `pull_records`, `pull_records_all_repositories` and `pull_records_outside_hub` are on.
  The rules (the topics `ci` and `merge` of `images/harness/topics/`) and the coordinator's hand-back (`agent_hub.coordinator.texts.HAND_BACK_OUTSIDE_HUB`) say that the hub starts the light checks, decides Ready from the records and asks its merge executor for such a pull request.
  A person still marks Ready and merges after `not_coordinated`, `other_organization`, `repository_not_reached`, `overview_only` or `no_checks`, and only a person's Ready ends a `draft_hold`.
  A person also merges where the hub holds the merge: for a pull request no admin's task created (`held:not_admin`), while the merge executor does not run, for a base outside `auto_merge.bases` (`develop` where the file lists none or the repository has none) or a release base, so a base `main`, `master` or `staging` always stays with a person, and for a head its rules leave to a person.
  Without `hub_self_merge` that is every head in no class: a head is in a class without a person only where a `tests` or `markdown` class of the default branch's `.github/auto-merge.json` takes every changed path (`hubfacts.head_class`), and a declared class (`bugfix`, `feature_off`) is never confirmed outside the core repositories.
  A repository with a trusted `.github/pr-guard.json` also waits for its guard's status.
  In a repository without that file the rules and the hand-back say that the review records stand in for the guard, so the hub merges there into `develop`, and that a file that exists but cannot be read or judged holds the head for a person (#2687).
  The hub tells no session of such a hold, so the rules let the session report in a plain sentence that the pull request is not merged, and why, while the base is no such base, or while `github.get_pull_request` still reads the pull request open an hour after it is ready, green and reviewed, since the hub builds the facts of at most 30 such pull requests an hour (`outside_merge.HOUR_MAX`).
  With the switch off both texts stay exactly as before.
  The runner names the switch in `harness.rule_switches` only to a guest with the change `OUTSIDE-HUB-RULES`, so the guest image and the runner with it are released before the switch is turned on.
- Not built yet, a later pull request behind the same switch: the installations of further organizations of the same account.

### The one activation

All switches of the coordinated repositories are turned on together in one pull request of DFXswiss/agent, on the owner's order and never by a task on its own.
That pull request changes nothing but the lines of the switches (`CONTRIBUTING.md`, "Switching a feature on or off is a one-line change").
The way back is a pull request that turns the same lines off and nothing else; then the comments hold again as before, and the records given meanwhile stay as history and count for nothing.
A pull request reviewed only by records meanwhile needs its reviews as comments again at its current head.
The pull requests of the other coordinated repositories merged after the activation are reverted with the way back, because their documents state the record alone.

The switches it turns on, each one line of `src/agent_hub/features.json`, in every environment of that file:

- `pull_records`, `task_todos`, `finding_classes` and `records_decide`.
- `e93_agent_db_authority`, where it is still off, and `pull_decision_read`, because the page shows the stored decision first.
- `ci_start_action`, because the comment command `/agent-ci run` ends with the comments.
- `pull_page_link`, because the page is the one place of the records.
- The switch of each other kind of record: `local_ci` (`pull_records_local_ci`), `visual_review` (`pull_records_visual_review`), `release` (`pull_records_release`), `closing` (`pull_records_closing`) and `notice` (`pull_records_notice`).

`pull_records_all_repositories` is not part of it: it concerns repositories without a decision of the hub, and it switches later, hard as well (section "Order of the work").

What must hold before the activation pull request merges; its text names each point with its evidence:

1. Every part is merged into `develop` and released with its switch off.
   These are the record of a review with the registration that decides it, the to-do list, the classes, the record deciding, and the devices reading the reviews from the hub.
   They are also every other kind of record with its readers, the start of checks as an action, the link line with the hub's job, the code that ends the comments with `records_decide`, and the end of the comparison of a comment with a record.
2. The binding documents, the session rules and the tests that pin them in DFXswiss/agent (subsection "When the comments end") are restated in a pull request of their own, merged before the activation.
   They state the rule by the switch: while `records_decide` is on, the record; while it is off, the comment; they name no environment.
3. Every device that runs sessions, the approval gate `agent/approval` or the CI controller runs a runner version that reads the records from the hub, as the hub's list of devices shows.
   The minimum runner version does not rise for it ([ADR-1932](adr/1932-the-minimum-runner-version-rises-for-vm-operation-only.md)), so the activation waits until no device runs an older one.
4. Every new or changed call of the project has its row in the [hub call inventory](hub-call-inventory.md) with its statements, and the repository's normal timing tests show, once before the activation, that it answers within its maximum on every single request.
   No measurement at production's volume is needed (the owner's decision in [KONZEPT.md](KONZEPT.md#regel-pull-request-records)).
5. Every other coordinated repository has its reviewed pull request ready that changes its documents and pinned tests (section "Other coordinated repositories"); a repository without such places needs none.
6. The tests of section "What must be shown when it is built" are green on the head of `develop`, with all switches on and with all switches off, `e93_agent_db_authority` included.

The order of the activation:

1. One commit of the activation pull request sets the lines of every switch above on, and nothing else.
2. The pull request merges on the owner's order; each hub turns the switches on with its deploy, as every switch.
3. The pull requests of the other coordinated repositories merge when the production hub runs with the switches on, in any order, so their documents state the record from the moment it holds there.

## What ends when the comments end

This section lists every place that writes a comment on a pull request automatically or reads one, and what takes its place.
The lines are those of commit `b0f8be74c154b9f004552318b6c0babe19ec72cc` of DFXswiss/agent.
Each entry names what the place writes or reads, what depends on it, what replaces it and what must hold before it switches.
What replaces a place is a kind of record of the closed list, a job of the hub, or nothing, because the place ends.
A precondition names a step of the section "Order of the work" or a switch of it.
All places switch together in the one activation; the subsections say which part each place needs built first.
Within a repository the entries stand in the order in which the parts they need are built.
A place that reads only what people write by hand stays, and its entry says so.

### DFXswiss/agent

#### With the record of a review

- `src/agent_hub/coordinator/texts.py:32`, with `src/agent_hub/coordinator/texts.py:46` and `src/agent_hub/coordinator/texts.py:50`: the prompt of a review run tells the reviewer to post its A38 review comment, or to answer with it under the profile `review`, and to give `review.verdict`.
  The session that posts the answer, and every reader of the comment below, depend on it.
  Replaced by: while `records_decide` is on, the prompt asks for the extended `review.verdict` with its clear half and for no comment; while it is off, the prompt stays as today.
  Precondition: the switches `pull_records` and `records_decide`, in the one activation.
  Built: the hub sets `Order.records` from `records_decide` (`src/agent_hub/coordinator/store.py:500`), and then `run_prompt` puts `RECORD_PART` in place of the comment's part (`src/agent_hub/coordinator/texts.py:733`) and the loop is `RECORD_LOOP` (`src/agent_hub/coordinator/texts.py:592`).
- `src/agent_hub/ghmirror/compare.py:151`: the mirror compares each review row the reader parsed with the review the mirror projected from the same comment.
  The mirror's open reasons depend on it.
  Replaced by: nothing; no comparison of a comment with a record exists, and the comparison of the mirror stays while review comments are mirrored.
  Precondition: none.

#### With the classes

- `src/agent_hub/pulls/a38_reviews.py:531` and `src/agent_hub/pulls/store.py:701`: the reader takes `defects` and, for Review 2, `blocks_merge` from the machine block of a comment and stores whether the row blocks the merge.
  The merge gate, Ready and the guard of open pull requests depend on it.
  Replaced by: the count of open merge blockers of the review record.
  Precondition: the switch `finding_classes`, after the record of a review.
  Built: with `finding_classes` on a v2 block counts `merge_blockers` in place of `blocks_merge` (`src/agent_hub/pulls/a38_reviews.py:570`), and the stored flag of the row is whether that count is above zero, `merge_blockers > 0` in the same boolean column (`blocks_merge_of`, `src/agent_hub/pulls/store.py:801`).
- `src/agent_hub/automerge/rules/review.py:182` and `src/agent_runner/github/review_rule.py:267`: the merge refuses a head whose Review 2 reports defects (`review2_defects`).
  Replaced by: the merge condition of the section "The rules that change", no open merge blocker at the head.
  Precondition: the switch `finding_classes`.
- `src/agent_hub/operations/readying.py:267`: Ready refuses a head whose Review 1 is not clean or whose Review 2 has defects.
  Replaced by: the Ready condition of the section "The rules that change".
  Precondition: the switch `finding_classes`.
- `src/agent_hub/pulls/every.py:83` and `src/agent_hub/openpulls/store.py:252`: the Pull Requests page names `review1_defects` and `review2_defects` as blockers, and the guard of open pull requests reads whether a counted Review 2 blocks.
  Replaced by: the count of open merge blockers.
  Precondition: the switch `finding_classes`.

#### With the record deciding

- `src/agent_hub/pulls/a38_reviews.py:1133` and `src/agent_hub/pulls/store.py:406`: the reader parses every comment of a pull request and writes the rows of `hub.core_review` and the review columns of `hub.core_pull`.
  The merge assessment, the plan of the pull request flow, the coordinator, the supervision and the Pull Requests page read those rows.
  Replaced by: the record, which writes the same rows in the transaction that stores it; the reader no longer writes review rows from new comments.
  Precondition: the switch `records_decide`.
  Built: for a listed coordinated repository the reader reads `records_decide` (`src/agent_hub/pulls/reader.py:299` and `src/agent_hub/pulls/reader.py:447`), and the rows of comments then neither count nor heal.
- `src/agent_hub/coordinator/machine.py:219`, `src/agent_hub/coordinator/store.py:243`, `src/agent_hub/supervision/facts.py:86`, `src/agent_hub/pulls/read.py:128`, `src/agent_hub/openpulls/store.py:252` and `src/agent_hub/automerge/hubfacts.py:875`: these read the rows of `hub.core_review` and the review columns of `hub.core_pull`, and the coordinator names a review by its comment ID.
  Replaced by: the same rows with the record as their source; where a reader names the source, it names the record.
  Precondition: the switch `records_decide`.
  Built: every assessment that decides by the kept facts takes Review 1 and Review 2 from the review columns (`src/agent_hub/automerge/review_columns.py:253`), and counts a run only while a review record of exactly the head has a review row of the column's result (`src/agent_hub/automerge/review_columns.py:73`).
  Built: a coordinator text names the hub's record where a review row names no comment (`src/agent_hub/coordinator/texts.py:781`).
  Built: every other reader that decides by the rows of the head counts only the rows of the source the switch names, the review records while it is on and the review comments while it is off, by the one condition of `src/agent_hub/pulls/review_source.py`; the rows of the other source stay as history and authorize nothing.
  Those readers are the coordinator's facts and own runs (`_REVIEWS`, `carry.OWN`), the supervision (`supervision/facts.py`), the guard's Review 2 (`openpulls/store.py` `_REVIEW2`) and the start of checks (`cistart/store.py` `PULL`).
  Built: the reader reads a pull request again whose review columns rest on the source the switch does not count (`Stored.stale_source`, `src/agent_hub/pulls/reader.py`), so the columns are written from the counted source at its next reconciliation.
  Built: until then no page shows such a run as the state: the pull request pages, the summary, the list of every open pull request and the task's glance (`src/agent_hub/pulls/read.py`, `src/agent_hub/pulls/every.py`, `src/agent_hub/glance/read.py`) answer a run that only rows of the other source hold as no review, and `merge_ready` and its class with it (`review_source.SHOWN`).
  The page of one pull request still lists its review comments, as history (`reviews`, `src/agent_hub/pulls/read.py:130`).
  The statements of this entry, with their tests, are in [F-PR2437](hub-call-inventory/F-PR2437.md).
  Their timing, with rows only of the source that does not count, is in [F-PR2451](hub-call-inventory/F-PR2451.md).
- `src/agent_hub/automerge/rules/guard.py:201`, `src/agent_hub/automerge/rules/guard_reviews.py:295`, `src/agent_hub/automerge/hubfacts.py:616` and `src/agent_hub/automerge/declared.py:205`: auto-merge reads the comments of the pull request from GitHub, selects the counted Review 1 and Review 2 as the guard does, and reads the line `Auto-merge class confirmed: <class>` from their text.
  The automatic merge of a pull request in a class depends on it.
  Replaced by: the review records of the head and the auto-merge class each confirms in its clear half.
  Built by DFXswiss/agent#2425: the class of each run's counted record in the review columns (`src/agent_hub/automerge/review_columns.py:115`, `_CLASS1` and `_CLASS2`; `confirmed_class`, `src/agent_hub/automerge/review_columns.py:231`), confirmed in every decision on the kept facts (`reviews_of`, `src/agent_hub/automerge/review_columns.py:253`; `src/agent_hub/automerge/hubfacts.py:1363`).
  The build's class reads no comment while the switch is on and keeps the class it owes (`head_class`, `src/agent_hub/automerge/hubfacts.py:632`).
  A build of the switch marks its facts (`records_built`, `src/agent_hub/automerge/hubfacts.py:858`).
  The build runs only for a pull request of a listed, coordinated repository, the scope in which the decision takes the records (`due`, `src/agent_hub/automerge/hubfacts.py:980`), so the switch never changes what the comments decide out of that scope.
  While the switch is on, unmarked facts with a class the comments confirmed, or with no draft hold beside a Review 1 a comment gave, are not fresh in that scope (`comment_decided`, `src/agent_hub/automerge/review_columns.py:187`; `fresh`, `src/agent_hub/automerge/hubfacts.py:1274`; `kept_many`, `src/agent_hub/automerge/hubfacts.py:1308`): the decision waits for the next build.
  A merge request that waits for facts keeps waiting without a claim meanwhile (`src/agent_hub/merging/executor.py:385`).
  Precondition: the switch `records_decide`.
- `src/agent_hub/coordinator/carry.py:131` and `src/agent_hub/coordinator/carry.py:252`: the carry-over of a clean review to a later head ([ADR-1468](adr/1468-carry-over-of-reviews-in-the-coordinator-mode.md)) takes its candidates by comment ID and reads the text of the older Review 2 comment from GitHub.
  Replaced by: the carried review record of [ADR-2930](adr/2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) (`src/agent_hub/pulls/review_carry.py`), which every reader of the reviews counts.
  Precondition: the switch `records_decide`.
  Built: with records deciding this carry judges nothing (`carry.judge_due`) and no judgement counts for an open head (`Facts.carry_on`); after the way back a judgement that names a record counts no more (`State.judged`, `src/agent_hub/coordinator/machine.py`).
  Built: the merge obligation keeps counting a judgement kept before ([ADR-1468](adr/1468-carry-over-of-reviews-in-the-coordinator-mode.md), amended on 2026-12-31).
  The statements of this entry and of the next, with their timing test, are in [F-PR2429](hub-call-inventory/F-PR2429.md).
- `src/agent_hub/coordinator/scope.py:71` and `src/agent_hub/coordinator/texts.py:76`: a scoped Review 1 ([ADR-1476](adr/1476-scoped-review-1-of-a-later-round-in-the-coordinator-mode.md)) names the earlier review comments with defects by their IDs in its prompt.
  Replaced by: the earlier review records and their findings, named by record.
  Precondition: the switch `records_decide`.
  Built: with records deciding the reviewed head is the newest clean Review 1 record on another head (`carry.RECORD_CANDIDATES`, `src/agent_hub/coordinator/carry.py`) and the findings are the review records with merge blockers since it, Review 2 included (`scope.RECORD_FINDINGS`, `src/agent_hub/coordinator/scope.py`); no comment is read or named.
  Built: a scope kept in the driver state from the other source, of comments while the switch is on or of records after the way back, goes into no job, which then reviews the whole diff (`State.scoped`, `src/agent_hub/coordinator/machine.py`).
  The scope keeps the record and each finding's record with its run, head and count of merge blockers (`machine.Found`); the findings' texts stay sealed, and with the switch off the scope reads and names the comments as before.
  Since #3099 no job carries a scope while the switch is on ([ADR-3099](adr/3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md)).
  A review job ordered before the switch is handed to no session and not offered again; the next pass orders anew from the records, Review 1 first (`machine.outdated`).
- `src/agent_hub/prflow/plan.py:34`: the hub's flow dispatches the light checks of a head after a clean Review 1, read from `hub.core_pull`.
  It is already the replacement of the CI gate workflow; its input becomes the record.
  Precondition: the switch `records_decide`.
  Built: with `records_decide` the passes take the reviews from the review columns of the records (`src/agent_hub/prflow/jobs.py:220`), and a clean Review 1 record of the head starts `ci_dispatch` (`src/agent_hub/prflow/plan.py:289`).
  Built: the hub carries that start out itself (pull request #2441): the planner marks `ci_dispatch` and `ci_recover` with `records` under a key of their own and records them in the mode `live` (`plan.hub_starts`, `store.record_new`).
  The job `prflow.dispatch` sends them through the shared provider's role `coordinator` and its operation `actions.dispatch`, only for the provider's organization and the repositories of its scope, with the claim, revalidation and run rows of `prflow.live` (`src/agent_hub/prflow/dispatch.py`).
  The workflows are those of `light.LIGHT`, else the `lifecycle.light_workflows` of the repository's trusted `.github/pr-guard.json` that the reader keeps with the facts of the pull request (`src/agent_hub/mergepolicy/inputs.py`).
  A head planned in the shadow before the switch gets its marked start from the next pass after it, without a push (`test_a_head_planned_in_the_shadow_before_the_switch_gets_its_start_after_it`); a start the hub cannot send is held and tried again, and after `store.LIVE_WINDOW` it is planned again.
  The job `prflow.ci_status` shows the state of these checks as the check run `agent/light-checks` on the page of the pull request (#2915, `src/agent_hub/prflow/cistatus.py`).
  The job `prflow.run_checks` shows every dispatched run there the same way ([ADR-3794](adr/3794-a-run-that-is-running-shows-as-running.md), `src/agent_hub/prflow/runchecks.py`).
- `src/agent_runner/workvm/full_suite.py:112`: a device holds the full suite until a succeeded `github.comment` of the head counted as a defect-free Review 1.
  Replaced by: the Review 1 record of the head, read from the hub.
  Precondition: the switch `records_decide`.
  Built: `refusal` (`src/agent_runner/workvm/full_suite.py:162`) reads the hub's answer for the bundled head, for `test.run` and `workvm_exec`; with records deciding only a clean Review 1 record of that head lets the run start and no comment is read (`held_by_records`, `src/agent_runner/workvm/full_suite.py:152`).
  The CI controller's own question to the runner takes the same answer (below).
- `src/agent_runner/github/a38_report.py:84`: a local CI report is posted only when its run started after the defect-free Review 1 comment of the head.
  Replaced by: the time of the Review 1 record of the head.
  Precondition: the switch `records_decide`.
  Built otherwise: in a coordinated core repository the report is the `local_ci` record, which alone counts, so the executor checks and posts nothing (`src/agent_runner/github/comments.py:108`); the order check reads the comments only for a report of a repository the hub keeps no row of (`not_core`, `src/agent_hub/operations/register.py:102`).
- `src/agent_runner/github/label_ci.py:201`, with the hub's check `src/agent_hub/operations/labels.py:70`: a device reads the comments for a defect-free Review 1 of the current head before an operation may add the label `ci`.
  Replaced by: the Review 1 record of the head, until the label starts nothing in the repository (below).
  Precondition: the switch `records_decide`.
  Built: with records deciding, the fact `review1` is the hub's count of a clean Review 1 record of the current head (`_head_facts`, `src/agent_runner/github/label_ci.py:247`) and no comment is read, and a failed read names it unknown, so the hub's check refuses; the check itself stays as it is.
- `src/agent_runner/github/review_rule.py:214`: the merge pre-check of a device reads the review comments at the head ([ADR-1153](adr/1153-a-merge-never-waives-review-2-or-its-fixes.md)).
  Replaced by: the review records of the head, which the hub's merge reads ([ADR-1905](adr/1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md)).
  Precondition: the switch `records_decide`.
  Built: `facts` and `refusal` of `src/agent_runner/github/review_rule.py` take the hub's answer for the head; with records deciding the two words are the hub's count of the records of exactly that head (`from_records`) and no comment is read, and a failed read is `unread`.
  No visual baseline carry applies to a record; the hub counts the model of Review 2 and the fallback itself.
  On the device `refusal` has no caller, since the hub's executor merges ([ADR-1905](adr/1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md)); only `facts` is reached, through the obligation after a merge (below).
  While the records decide, the refusals of a missing or not clean Review 1 or Review 2 record ask for the record with `review.verdict` instead of a comment, and a failed read names the hub (`RECORD_CODES`).
- `src/agent_runner/contexts/obligations.py:134`, with `src/agent_runner/github/review_rule.py:344` and `src/agent_runner/github/review_rule.py:224`: after a merge a device reads the review comments at the merged head and sends their facts with `POST /v1/device/pr-outcomes`.
  The hub opens an obligation of the task from those facts (`src/agent_hub/tasks/obligations.py`, [ADR-1153](adr/1153-a-merge-never-waives-review-2-or-its-fixes.md)).
  The text the session then gets asks it to post the missing reviews as review comments on the merged pull request (`src/agent_runner/contexts/obligations.py:61` to `src/agent_runner/contexts/obligations.py:66`).
  Replaced by: the review records of the merged head, read from the hub, and a text that asks for `review.verdict`.
  Precondition: the switch `records_decide`.
  Built: `read` of `src/agent_runner/contexts/obligations.py` hands the hub's answer to `review_rule.facts`, so with records deciding the facts are those of the records, and the instruction asks for `review.verdict` (`TEXT_RECORDS`).
- `src/agent_runner/github/approval_gate.py:361` and `src/agent_runner/github/approval_gate.py:458`, with `src/agent_cli/a38_guard.py:3592`: the approval gate reads the review comments for its review rule and for the review evaluation of its live assessment (`assess_pull`, called at `src/agent_runner/github/approval_gate.py:476`).
  The check run `agent/approval` depends on it.
  Replaced by: the review records of the head, read from the hub.
  Precondition: the switch `records_decide`.
  Built: with records deciding, the review rule of the gate is a clean Review 1 record and a clean counted Review 2 record of exactly the head (`record_reasons`), with the review threads and the owner's waiver read as before, and the gate's own assessment leaves out the reasons of its review evaluation of the comments (`_without_reviews`); a failed read of the hub is a reason.
  The trusted `one_review_authors` waive no Review 2 while the records decide, as for a merge.
- `src/agent_cli/a38_guard.py:3660` to `src/agent_cli/a38_guard.py:3662`: the same live assessment selects the author's local CI report among the comments, apart from the reviews.
  It reads the report comment while the switch of the kind `local_ci` (`pull_records_local_ci`) is off; that switch turns on in the one activation together with `records_decide`.
  Replaced by: the `local_ci` records of the head, read from the hub (`agent_runner.github.a38_local_ci`) and written as report comments (`agent_cli.local_ci_gate.as_comments`) for the same selection and report gate.
  Precondition: the start of the kind `local_ci` (below).
- `src/agent_cli/a38_review.py:1841` and `src/agent_cli/a38_review.py:1857`, called at `src/agent_cli/a38_review.py:2467` through `src/agent_runner/github/approval_gate.py:361`: the review rule reads the unresolved review threads and their decision markers.
  It stays: a review thread is what people write by hand (section "What stays on GitHub").
- `src/agent_runner/github/approval_gate.py:310` with `src/agent_runner/github/approval-policy.json:48`: the approval gate reads the owner's Review 2 waiver from the comments of listed accounts; none is listed today.
  It stays: the waiver is a person's decision (section "What stays on GitHub").
- `src/agent_hub/automerge/rules/draft_hold.py:102` and `src/agent_hub/automerge/rules/draft_hold.py:113`, copied from `src/agent_cli/a38_guard.py:3129` and `src/agent_cli/pr_lifecycle.py:242` and used at `src/agent_hub/automerge/hubfacts.py:794`: auto-merge releases a person's draft hold by a first-run review comment of the current head that is newer than the hold.
  Replaced by: the time of the Review 1 record of the head.
  Precondition: the switch `records_decide`.
  Built by DFXswiss/agent#2425: with the switch on the build reads no comment for the hold and keeps a hold that holds with the time the person set it (`held_since`, `src/agent_hub/automerge/rules/draft_hold.py:127`, called at `src/agent_hub/automerge/rules/guard.py:239`; the fact `draft_held_at`, `src/agent_hub/automerge/hubfacts.py:763`).
  Every decision on the kept facts ends it when the Review 1 record of exactly the head is newer, by the same rule (`draft_hold.released`, `src/agent_hub/automerge/rules/draft_hold.py:119`).
  The time of that record is read in the statement of the review columns (`_RECORD1_AT`, `src/agent_hub/automerge/review_columns.py:122`; `released`, `src/agent_hub/automerge/review_columns.py:241`; `src/agent_hub/automerge/hubfacts.py:1366`); a carried Review 1 ends no hold.
  Facts of a build without the switch with no hold beside a Review 1 a comment gave are not fresh while the switch is on, in the scope where the records decide (`comment_decided`, `src/agent_hub/automerge/review_columns.py:187`), as above.
  Only a missing Review 1 shows that no comment ended a hold; the Ready rule's own reading of the timeline does not, since it reads incomplete events otherwise.
- `src/agent_runner/ci/github.py:899`, `src/agent_runner/ci/github.py:1021` and `src/agent_runner/ci/controller.py:1451`: the CI controller reads the Review 1 comment of a head to release the checks of `.agent/ci.json` and to dispatch the CI gate when the label `ci` came after the comment.
  In a repository whose `.github/pr-guard.json` names `lifecycle.light_workflows`, it reads that key and dispatches those workflows itself after the Review 1 comment (`src/agent_runner/ci/github.py:1084`, `src/agent_runner/ci/controller.py:1516`).
  Replaced by: the Review 1 record of the head, read from the hub; the dispatch is the hub's job `ci_dispatch`.
  Precondition: the switch `records_decide`.
  Built: the hub dispatches the light workflows of every such repository itself while the record decides, from the trusted `lifecycle.light_workflows` it keeps with the facts of the pull request (`prflow.dispatch`, pull request #2441).
  Not in a repository whose light checks the platform runs itself (`light.PLATFORM`, DFXswiss/backend): the controller starts its checks of `.agent/ci.json` on the clean Review 1 record, and no runner takes that repository's GitHub workflows.
  There the hub plans no start, recovery, `ci_lost` or re-run of a GitHub workflow, and its dispatch holds a start recorded before as `held:platform_ci` (DFXswiss/agent#2494).
  When the light checks of such a head have not begun two minutes after its clean Review 1, as neither a commit status nor a check run `agent/ci` of the platform's App says, the hub orders their start itself and repeats it until they have (job `cistart.owed`, [ADR-3419](adr/3419-the-hub-starts-the-light-checks-a-controller-owes.md)).
  Such an order starts the light checks of the base's definition and never a heavy one.
  Built: the controller names the pull request in its question `review` (`number`), and the runner's answer (`src/agent_runner/ci/area.py`) is the hub's count of a clean Review 1 record of that head of that pull request with `records` true.
  The answer names what the record is in `record` (`clean`, `missing`, `not_clean`, `unread`) and the code of a failed read in `unread` (`review_records.unread_code`), which the controller logs as `ci.review_unread` while it holds.
  One function answers whether the head is reviewed now, for the gate and for every queued check alike (`_review1`, `src/agent_runner/ci/controller.py:2956`).
  The controller keeps no switch: except for a head of the release rule (ADR-957), `_review1` asks the runner's `review` first, every time (`src/agent_runner/ci/controller.py:2979`), and that answer alone names the rule.
  With `records` true the hub's clean Review 1 record counts; no record, a record that no longer counts and a hub answer the runner could not read hold, and the reason is logged (`ci.review_revoked` with `why`).
  With `records` true it reads no comment and starts neither the gate nor the light workflows, since the hub dispatches them.
  With `records` false or absent in an answer it is the comment rule as before (`_by_comments`, `src/agent_runner/ci/controller.py:2985` and `src/agent_runner/ci/controller.py:2997`): this device's record of the Review 1 comment, else GitHub at most once per poll interval, and a comment the comment rule counted stays counted without a new read at GitHub (`src/agent_runner/ci/controller.py:3007`).
  The refusal `unknown_op` of an older runner is the one refusal that means the comment rule (`src/agent_runner/ci/controller.py:2982`).
  A runner that is away, answers `not_ready` or `internal` or refuses otherwise leaves the rule unknown: the head is held, `ci.review_unknown` is logged, each held check's status and `agent/ci` name the runner's wait (`WAIT_RUNNER`) instead of the general hold until the runner answers, and the next poll or tick asks again.
  A draft that is not followed yet is asked for again on every tick until an answer comes (`Controller.missed`).
  The runner reads the hub's count beside its main loop and gives a clean record whose answer came too late to the next question, within 30 s (`src/agent_runner/ci/beside.py`); every other late answer is read anew.
  One behaviour differs from before the review records while the switch is off, as the owner decided: a runner that is away or refuses holds a start until it answers again - a delay, never a wrong start.
  With the switch off the runner answers `review` without a hub call: `review_records.read` returns `COMMENTS` before any request (`src/agent_runner/github/review_records.py:215`), and the runner answers from this device's record (`src/agent_runner/ci/area.py:734`).
  Nothing that starts something relies on a remembered Review 1 (`Head.reviewed`) or switch: a queued check asks `_review1` at every tick (`src/agent_runner/ci/controller.py:2885`), and the gate at every poll for every head except a followed head with a held check, which the tick of the same round reads (`src/agent_runner/ci/controller.py:1561`).
  Compared with before the review records, the runner is asked `review` for every such decision, also for a head whose comment counted and for a head the controller does not follow; the reads at GitHub stay as before.
  The runner's answer of `retry` names the retry schedule alone again (`src/agent_runner/ci/area.py:756`, `src/agent_runner/ci/controller.py:2850`).
  Changed with the rule (#2345): `src/agent_runner/ci/controller.py:706`, `:1539`, `:1561`, `:1569`, `:2850`, `:2956`, `:2979`, `:2982`, `:3030` (`records_on`, `records_read`, `_records_mode` and `Head.recorded` removed); `src/agent_runner/ci/area.py:21`, `:71`, `:756`; `tests/platform/runner/ci/test_controller.py:171` and `:1092`; `tests/platform/runner/github/test_records_places.py`.
  The switch reaches the controller with the runner's next answer of `review` after the device state named it, as it reaches every other place of the device with the next fetch of the device state.
  So the switch may turn on only once the hub's `ci_dispatch` is carried out.
  Built: the hub carries it out with the job `prflow.dispatch` while the switch is on (pull request #2441).

#### When the comments end

The comments of every coordinated repository end together with `records_decide` in the one activation; no switch ends them for one repository.

- `src/agent_runner/github/comments.py:91`, with `src/agent_runner/github/a38.py:147` and `src/agent_runner/github/comments.py:86`: the executor of `github.comment` posts a review comment once the guard's parser (`src/agent_cli/a38_review.py:2521`) would count it, and lets the model names of the record pass the rule against vendor names.
  Every reader of review comments depends on it.
  Replaced by: the record of `review.verdict`; the operation stays for comments that are no record.
  Precondition: the switch `records_decide`, in the one activation.
- `src/agent_runner/github/text_gate.py:270`, `src/agent_runner/github/text_rules.py:395` and `src/agent_runner/github/text_rules.py:897`: the comment gate tells a review or a report from other comments and checks its shape.
  Replaced by: the refusals of the record's registration (section "Shapes"); the gate keeps judging other comments and the pull request text.
  Precondition: the switch `records_decide`, in the one activation.
- A device reads the review comments of the head for the registration, and the hub claims one review comment of a kind per head and refuses a second with `review_duplicate` ([ADR-1145](adr/1145-one-review-comment-per-head.md)).
  At `src/agent_runner/github/review_once.py:239`, `src/agent_runner/operations/register.py:40`, `src/agent_hub/operations/register.py:1145`, `src/agent_hub/operations/reviews.py:188` and `src/agent_runner/subagents/guest_features.py:446`.
  Replaced by: the uniqueness of the record row and its refusal `review_recorded`; `hub.review_claim` keeps its rows.
  Precondition: the switch `records_decide`, in the one activation.
  Built: with `records_decide` the hub ends a review comment of a pull request whose review the record decides (`src/agent_hub/operations/register.py:912`, `src/agent_hub/operations/reviews.py:350`), and the device names the refusal (`src/agent_runner/operations/failures.py:96`).
- `src/agent_runner/contexts/involvement.py:118`: a `github.comment` with `a38_review` gives the task the role `reviewed` on the pull request.
  Replaced by: the role `reviewed` from the `review.verdict` that gives the record.
  Precondition: the switch `records_decide`, in the one activation.
  Built: `review.verdict` gives the role `reviewed` (`src/agent_runner/contexts/involvement.py:86`).
- `.github/workflows/ci-after-review-1.yml:68` and `.github/workflows/ci-after-review-1.yml:92`: the CI gate runs on every new comment and dispatches the light checks for a defect-free Review 1 comment of a trusted poster ([no CI before Review 1](adr/902-no-ci-before-review-1.md)).
  Replaced by: the hub's job `ci_dispatch` on the Review 1 record; the workflow ends.
  For a pull request whose responsible task belongs to a workgroup with the setting `hub_leads` on (ADR-1417, addendum of 2026-12-28), a light run that only its time limit or a proven failure of a runner or of GitHub ended is started once more as well (`ci_recover` with the reason `time_limit`, ADR-1661).
  Precondition: the switch `records_decide`, in the one activation, which also starts the light checks on the record.
  Built: the hub's job `prflow.dispatch` starts them on the record while the switch is on (pull request #2441).
  Built: nothing of the platform starts the gate while the record decides (pull request #2440, the entry below; the CI controller already starts it no more, `_gate` at `src/agent_runner/ci/controller.py:1588`).
  The file stays at the activation and has no effect then: the hub ends every review comment of a pull request whose review the record decides (`src/agent_hub/operations/register.py:912`), so no defect-free Review 1 comment of a trusted poster comes for it to dispatch on.
  It is the way back as well: with the switch off again it starts the light checks as before.
  Its removal, with its entries in the inventory of triggers (below), is a pull request of its own after the activation, once the way back is given up.
- `src/agent_hub/automerge/store.py:905` with `src/agent_runner/github/automerge.py:569`: auto-merge orders the device to start the CI gate for a head with a clean Review 1 and no run of a required light workflow, once per head (`dispatch_wanted`, `State.dispatched`).
  `src/agent_runner/github/pull_update.py:281` (`start_gate`): an update that adds the label `ci` to a draft dispatches the gate.
  The gate reads the Review 1 comment, so while the record decides either start starts nothing and spends auto-merge's one start of the head.
  Replaced by: the hub's job `ci_dispatch` on the Review 1 record, planned again by the passes of the flow after a start that brought no run (`ci_recover`, then `ask` with `ci_lost`, once per head and cycle).
  Precondition: the switch `records_decide`, in the one activation.
  Built: while the record decides for a pull request in its scope, auto-merge orders no start and keeps `dispatched` empty (`_facts` with `records`, `src/agent_hub/automerge/store.py:905`), so an older runner simply gets no order (pull request #2440).
  Built: the update sends no dispatch and reads nothing for it, logged as `gate=records`, when the pre-check's facts of the label say that the records decide (`records_decided`, `src/agent_runner/github/pull_update.py:308`); with the switch off both places are as before.
  Built: those facts name the records also when the pre-check finds `ci` already present (`_present`, `src/agent_runner/github/label_ci.py:235`), so an update whose own read no longer finds the label starts no gate either, and the company App's token then asks no `actions: write` (Review 2 of #2440, pull request #2441).
  The flow plans the start and its recovery by itself (`tests/platform/hub/prflow/test_facts.py`, `test_with_records_the_passes_plan_the_light_checks_again_by_themselves`).
  Built: while the record decides the planner marks the start and its recovery (`plan.RECORDS`, `hub_starts`, `src/agent_hub/prflow/plan.py`) and records them in the mode `live`, and the hub's job `prflow.dispatch` carries them out through the shared provider's role `coordinator` (`src/agent_hub/prflow/dispatch.py`, pull request #2441); `hub_pr_live`, `live.WRITER` and Ready stay as they are.
- `src/agent_runner/github/comments.py:40`, `src/agent_hub/coordinator/machine.py:200`, `src/agent_hub/coordinator/texts.py:285` and `src/agent_hub/prflow/triggers.py:72`: the label `ci` is set on a draft right before its Review 1 comment, by the device or by the hub, so the CI gate starts.
  Replaced by: nothing; the light checks start on the record, and the label starts nothing.
  Precondition: the switch `records_decide`, in the one activation.
  Built: while the record decides the coordinator gives no job for the label (`src/agent_hub/coordinator/machine.py:1087`) and ends an open write of it (`src/agent_hub/coordinator/writes.py:404`); the device sets the label only before a review comment, of which none is posted then.
- `src/agent_hub/coordinator/writes.py:271`, `src/agent_hub/coordinator/texts.py:576` and `src/agent_hub/coordinator/machine.py:200`: the hub posts the review comment of a clean review run it started, built from facts.
  Replaced by: the `review` record the reviewing subagent gives; the hub's write of it ends, because the hub cannot author the sealed half.
  Precondition: the switch `records_decide`, in the one activation.
  Built: `record_review` records nothing while the record decides (`src/agent_hub/coordinator/writes.py:294`), and an open write of a review comment is ended (`src/agent_hub/coordinator/writes.py:404`).
- `src/agent_hub/github_echo.py:443`: the hub recognises a comment the platform wrote when its `issue_comment` delivery comes back.
  Replaced by: nothing for records, of which no write is left; it stays for the writes that remain.
  Precondition: the switch `records_decide`, in the one activation.
- `src/agent_hub/prflow/triggers.py:87` and `src/agent_hub/prflow/triggers.py:221`: the inventory of triggers names the review comment as evidence and the `issue_comment` event as a start of the CI gate.
  The entry of `issue_comment` names `.github/workflows/ci-after-review-1.yml`.
  Replaced by: an evidence entry that names the record; when the CI gate workflow ends, its file leaves the entries of the inventory.
  The release gate has no `issue_comment` trigger; it reads the release records people write when it runs (section "What stays on GitHub").
  Precondition: the switch `records_decide`, in the one activation, with the end of the CI gate workflow.
- The rules a session gets tell it to post review comments with `github.comment` and `"a38_review": true`, to start the full suite after the Review 1 comment, and when to set the label `ci`.
  At `images/harness/RULES.md:342`, `images/harness/RULES.md:803`, `images/harness/RULES.md:814`, `images/harness/RULES.md:827`, `images/harness/RULES.md:851`, `images/harness/RULES.md:865`, `images/harness/RULES.md:892`, `images/harness/RULES.md:923`, `images/harness/RULES.md:1187` and `images/harness/RULES.md:1420`.
  Replaced by: rules that name `review.verdict` and the Review 1 record.
  Precondition: a pull request of their own before the activation restates them by the switch: while `records_decide` is on, the record alone; while it is off, the comment alone.
- `src/agent_hub/notices/pull.py:95`, `src/agent_cli/a38_head_class.py:383` and `src/agent_platform/guide.md:1204`: a notice, the start text of a reduced review and the guide name the review comments of a head.
  Replaced by: texts that name the review records of the head.
  Precondition: the switch `records_decide`, in the one activation.
  Built: the notice at `src/agent_hub/notices/pull.py:98` (`records`), the start text of `agent a38 review-scope --records` at `src/agent_cli/a38_head_class.py` (`reviewed_class`, `start_text`: the record of the run at the head) and the guide at `src/agent_platform/guide.md:1206`.
  That command answers class `full` but for the reduced review of a conflict resolution ([ADR-3099](adr/3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md)).
- The binding documents describe the review comment, its machine block, its order before the full suite and the CI gate.
  They are the lines that match `review (1 )?comment` in any case, also across a line break, counted per file at that commit.
  `CONTRIBUTING.md` (22), `DESIGN.md` (4), `docs/a38.md` (53), `docs/a38-guard.md` (47), `docs/pull-request-lifecycle.md` (29), `docs/issue-coordinator.md` (18), `docs/pr-process-measurement.md` (4) and `docs/github-app-company-identity.md` (1).
  `docs/platform/KONZEPT.md` (1), `docs/platform/spec/16-ci-runners.md` (13), `docs/platform/spec/03-api.md` (8) and `docs/platform/spec/07-testing.md` (7).
  `docs/platform/spec/05-runner.md` (5), `docs/platform/spec/02-data-model.md` (4), `docs/platform/spec/15-prerequisites.md` (3), and one each in `docs/platform/spec/00-overview.md`, `docs/platform/spec/01-requirements.md` and `docs/platform/spec/04-crypto.md`.
  `docs/platform/runbooks/ci-controller.md` (15), `docs/platform/runbooks/auto-merge.md` (6), `docs/platform/runbooks/hub-operation.md` (2) and `docs/platform/runbooks/platform-release.md` (1).
  `examples/a38-review-comments.md` (4), `images/harness/RULES.md` (23), `src/agent_cli/skills/pr-review/SKILL.md` (3) and `src/agent_platform/guide.md` (1).
  `docs/platform/key-model.md:1222` and `docs/platform/github-events.md:107` name the Review 1 comment once each.
  Header comments and texts outside the documents name it as well, and change with the same switch.
  At `.github/workflows/platform-pr-check.yml:23`, `.github/workflows/platform-static.yml:7`, `.github/workflows/platform-static.yml:17`, `.github/workflows/test.yml:7` and `.github/workflows/platform-runner.yml:10`.
  At `.github/a38.json:146`, `.github/a38.json:256`, `deploy/monitoring/alerting/ci-queue.yaml:6`, `deploy/monitoring/alerting/ci-queue.yaml:107`, `scripts/review_hold.py:6`, `scripts/review_hold.py:8`, `scripts/hub_test_operations.py:44` and `scripts/hub_test_operations.py:163`.
  At `contracts/ops/objects.json:428`, `contracts/ops/objects.json:2419`, `contracts/events/objects.json:4729`, `contracts/api/task-glance.response.json:273`, `contracts/api/objects.json:8292`, `contracts/api/pull.request.json:5` and `contracts/api/pull.response.json:5`.
  At `contracts/api/device-operations.request.json:108`, `contracts/api/device-operations.request.json:218`, `contracts/api/device-operations.request.json:348`, `contracts/api/device-state.response.json:1406` and `contracts/audit/pr.auto_merge.json:278`.
  At `web/src/core/i18n/errors.en.json:369`, `web/src/core/repos/openAll.ts:66`, `web/src/core/pulls/instruction.ts:29` and `web/scripts/error-texts.json:2021`, with their tests `web/tests/core/pulls/address.test.ts:66`, `web/tests/ui/one-place.test.tsx:177`, `web/tests/ui/one-place.test.tsx:513` and `e2e/platform/specs/e2e-65-fix-conflicts.spec.ts:109`.
  Texts below `src/` that sessions, members or operators get name the comment as the rule as well, counted per file as the lines of their strings that match, a match across a line break or two joined strings at its first line.
  Refusals and texts of a device: `src/agent_runner/github/fix_instruction.py` (1: `:38` to `:39`, the instruction to fix merge conflicts), `src/agent_runner/operations/failures.py` (3: `:81` `label_forbidden`, `:83` `review_duplicate` and `:112`), `src/agent_runner/github/label_ci.py` (7) and `src/agent_runner/github/review_rule.py` (3).
  More of a device: `src/agent_runner/github/dispatch_facts.py` (1: `:64` `LIGHT_REFUSED`), `src/agent_runner/github/ready_rule.py` (1: `:30`, and `:37` names the Review 1 and Review 2 comment), `src/agent_runner/github/text_rules.py` (2), `src/agent_runner/github/a38.py` (1), `src/agent_runner/github/review_once.py` (1) and `src/agent_runner/github/approval_gate.py` (1).
  More of a device: `src/agent_runner/workvm/full_suite.py` (2), `src/agent_runner/contexts/obligations.py` (1: `:64`) and the commit status of held checks `src/agent_runner/ci/aggregate.py` (1).
  Of the hub: `src/agent_hub/autofix/instruction.py` (1: `:34` to `:35`, the instruction to fix merge conflicts), `src/agent_hub/automerge/rules/light.py` (1: `:34` `light_missing`), `src/agent_hub/automerge/rules/review.py` (3), `src/agent_hub/automerge/rules/text.py` (2), `src/agent_hub/automerge/rules/guard_copy.py` (1) and the prompts of `src/agent_hub/coordinator/texts.py` (11).
  For operators: the metric texts of `src/agent_runner/ci/controller.py` (2) and the table bounds of `src/agent_hub/storage/bounds.py` (3).
  Of the command line: `src/agent_cli/a38_guard.py` (2), `src/agent_cli/a38_review.py` (4), `src/agent_cli/pr_lifecycle.py` (2) and `src/agent_cli/a38_visual_record.py` (1).
  Of the script-owned coordinator of the command line: `src/agent_cli/coordinator_a38.py` (17), `src/agent_cli/coordinator_checks.py` (2) and `src/agent_cli/coordinator_github.py` (1).
  Each text changes in the pull request that changes its rule, or ends with its code.
  The other matching lines below `src/` are the two documents named in the list of documents above (`src/agent_cli/skills/pr-review/SKILL.md` and `src/agent_platform/guide.md`), code comments, docstrings, migrations and the contract change record `src/agent_guest/contract_changes/ADR-1145.json:2`.
  No session, member or operator gets the comments, docstrings, migrations or the change record as a rule.
  The comments and docstrings change with the code they describe; the migrations and the change record stay, as migrations on the base branch and the records below `contracts/changes/` do.
  `docs/platform/agents.md:469` and `web/public/agents.md:469` are former copies of `src/agent_platform/guide.md` with other line breaks ([ADR-492](adr/492-one-source-for-the-agent-guide.md)); the build serves `/agents.md` from the guide, and the copies stay until a person removes them.
  `REVIEW.md:72` names the line of the auto-merge class in the review comment, which the rule does not match.
  The decisions, inventories, measurements and acceptance notes below `docs/platform/` and below `contracts/changes/` record what held when they were written and stay.
  Replaced by: the same rules stated for the record.
  Precondition: a pull request of their own before the activation restates the documents by the switch `records_decide`; a document that states the comment alone after the activation is a `false_rule`.

#### When each other kind of record starts

Each kind is built behind its own switch, and every kind starts in the one activation, together with `records_decide`.

- The coordinator's closing comment ([coordinator mode](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md)) is posted by the session or by the hub.
  At `src/agent_hub/coordinator/texts.py:272`, `src/agent_hub/coordinator/texts.py:515`, `src/agent_hub/coordinator/texts.py:279`, `src/agent_hub/coordinator/texts.py:547`, `src/agent_hub/coordinator/machine.py:1139` and `src/agent_hub/coordinator/writes.py:180`.
  Replaced by: the `closing` record of the hub.
  Precondition: the start of the kind `closing`, the switch `pull_records_closing`, with `records_decide` (section "Closing and notice records"); there the job names `RECORDED_CLOSING` of `src/agent_hub/coordinator/texts.py` and nobody posts the comment.
- `src/agent_hub/dfx_app/provider.py:141` and `src/agent_hub/modes/catalog.py:113`: the hub's write path `pull.comment` and the description of the coordinator mode.
  Replaced by: nothing; the path ends once the review comment, the label `ci` and the closing comment of the hub have ended.
  Precondition: the start of the kind `closing` and the switch `records_decide`, both in the one activation.
- `src/agent_cli/a38.py:2436`, `src/agent_cli/local_ci.py:422`, `src/agent_runner/github/a38_report.py:110` and `src/agent_cli/a38_guard.py:684`: `agent a38 run` writes the local CI report, `github.comment` posts it after the guard's report gate, and the guard chooses the author's report among the comments.
  DFXswiss/agent needs none, because its guard configuration sets `public_ci_on_github` (`.github/pr-guard.json:3`).
  Auto-merge knows the marker `DFX-LOCAL-CI:v1` of a report (`src/agent_hub/automerge/rules/text.py:92`), and its copy of the guard uses it to spot a comment that is both a report and a review (`src/agent_hub/automerge/rules/guard_copy.py:177`).
  The approval gate's live assessment selects the report at `src/agent_cli/a38_guard.py:3660` to `src/agent_cli/a38_guard.py:3662` and reads the report comment while the switch of the kind `local_ci` is off (subsection "With the record deciding").
  Replaced by: the `local_ci` record, which the approval gate then reads from the hub as well.
  Precondition: the start of the kind `local_ci`.
- `src/agent_cli/a38_visual.py:452`, `src/agent_cli/a38_visual.py:519` and `src/agent_hub/automerge/rules/visual_copy.py:393`: the visual review of screenshot baselines is written as a comment and read by the guard and by auto-merge.
  Replaced by: the `visual_review` record.
  Precondition: the start of the kind `visual_review`.
- `CLOSE` and `CLOSE_RECORDED` of `src/agent_hub/notices/pull.py`, with the guard `src/agent_hub/openpulls/store.py`: a notice asks the session to close a pull request with a comment that says why; since 2026-12-27 it no longer asks for a wait.
  The guard of open pull requests leaves a pull request alone that waits for a person by the hub's row.
  Replaced by: a `notice` the session gives, with the reason in its sealed half (the parameter `notice` of `github.update_issue`, which records only a close).
  Precondition: the start of the kind `notice`, the switch `pull_records_notice`, with `records_decide` (section "Closing and notice records"); there the notice names `CLOSE_RECORDED` instead.
- The release gate reads the release review record and the Cloudflare security review record from comments of listed recorders, and posts the status `release gate`, which the hub's merge into `main` waits for and no ruleset requires.
  An administrator of the organization may approve the release past a gate that failed, is missing or still runs ([ADR-1821](adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 12).
  At `.github/workflows/platform-release-gate.yml:257` and `.github/workflows/platform-release-gate.yml:261`.
  A record counts only when a listed recorder wrote it as a person, never through an App.
  Replaced by: nothing; the gate keeps reading the records people write by hand (section "What stays on GitHub"), and the `release` record keeps the result of the reviews a person started on the platform.
  Precondition: none of the platform; a replacement of the gate is the decision of the repository's admins.

#### The guard's workflow code

No coordinated repository installs the guard workflow any more; the approval gate above runs the guard's code inline (section "Repositories that run a guard workflow").
These places ran only in a repository that installed the workflow, and they end with it.
Their precondition is that the hub decides Ready, CI and merge for every repository that could still install it.

- `examples/a38-guard.yml:26` and `.github/actions/a38-guard/action.yml:108`: the guard workflow runs on every comment with a review or report marker.
  Replaced by: nothing; the workflow ends in that repository.
- `src/agent_cli/a38_guard.py:3012`, `src/agent_cli/a38_review.py:1711` and `src/agent_cli/a38_review.py:2323`: the guard reads all comments and selects the review and report comments that count for Ready and the merge.
  These functions are no workflow code alone: the approval gate runs them live (`src/agent_runner/github/approval_gate.py:361`, `src/agent_runner/github/approval_gate.py:476`).
  Replaced by: in the workflow, nothing, since it ends; in the approval gate, the review records at `records_decide` and the `local_ci` record at the start of its kind (subsection "With the record deciding").
- `src/agent_cli/a38_guard.py:3806` with `src/agent_cli/a38_guard.py:4037`, and `src/agent_cli/a38_guard.py:3713` with `src/agent_cli/a38_guard.py:3783`: the guard posts and updates its assessment comment and its request for a maintainer's approval.
  Before it writes, its publication looks up its own earlier comment by the guard's marker (`src/agent_cli/a38_guard.py:3690` to `src/agent_cli/a38_guard.py:3693`, `src/agent_cli/a38_guard.py:4015`); the live assessment of the approval gate does neither.
  Replaced by: the stored decision and its blockers on the page.
- `src/agent_cli/pr_lifecycle.py:184`, with `src/agent_cli/pr_lifecycle.py:634`, `src/agent_cli/pr_lifecycle.py:695`, `src/agent_cli/pr_lifecycle.py:728`, `src/agent_cli/pr_lifecycle.py:811` and `src/agent_cli/pr_lifecycle.py:976`: the guard records its Ready and draft transitions, its authorization of held runs, cancelled runs, the CI result and a heavy suite started by hand.
  Replaced by: a `notice` of the hub for cancelled and hand-started runs; the hub approves held runs from its own facts, and the other records end.
- `src/agent_cli/workflow_approval.py:494`: the guard reads the review comments again before it approves the first runs of a fork.
  Replaced by: the hub's approval of held runs from its own facts.

#### Comment commands and the older command-line paths

- `src/agent_runner/ci/github.py:1204`: once per poll the CI controller reads the newest 100 comments of the whole repository for a line `/agent-ci run <head sha> [<check> ...]` ([ADR-889](adr/889-one-ci-start-rule.md)).
  A command counts only when its author is a person's account (GitHub type `User`, never a bot or an App) with the permission `admin`, `maintain` or `write` on the repository; a session posts it only on a person's explicit order.
  It starts the named light checks of `.agent/ci.json` for exactly the current head of an open pull request; without names, or for a heavy check, it starts nothing ([ADR-4552](adr/4552-no-heavy-check-runs-in-the-ci.md)).
  A named light check runs also on a draft without the label `ci`.
  Where records decide, the light checks start by themselves on such a draft once its Review 1 record without a merge blocker is stored (ADR-889 section 2 point 2).
  On an ordinary head every check so started still waits for the head's Review 1 comment ([ADR-655](adr/655-full-suite-after-review-1.md), `Controller._accept` in `src/agent_runner/ci/controller.py`).
  The head of a configured release rule, also `develop` -> `staging`, counts as reviewed from its acceptance and waits for none.
  A check that already has a run on the head starts again by a command only when that run ended `error` or `cancelled` ([ADR-889](adr/889-one-ci-start-rule.md), addendum of 2026-12-29, point 8).
  On a draft without `ci` only a command starts a check.
  A command for another head starts nothing.
  The controller reads it only for a repository in its configuration; the configuration of DFXswiss/agent is the owner's decision (`docs/platform/runbooks/ci-controller.md`, section 10), and no workflow of it runs a heavy suite ([ADR-4554](adr/4554-no-workflow-runs-a-heavy-suite.md)).
  `images/harness/RULES.md:864` to `images/harness/RULES.md:865` names the command and `workflow_dispatch` to sessions.
  `src/agent_hub/prflow/triggers.py:57` lists it as a command that is `ignored` once the hub alone coordinates the repository.
  Replaced by: the start of checks as a platform action for a member with write rights, which the controller takes from the hub, with the same effect (section "Order of the work").
  Precondition: that action exists; the command keeps working until the one activation.
  The controller ends it with the switch `ci_start_action`: while the device's read of the starts says that the hub offers them, a new command is handled and starts nothing, and while that read fails a new command waits for the next poll.
- `src/agent_cli/conflict_mandate_github.py:199` and `src/agent_cli/conflict_mandate_github.py:343`: the conflict worker takes its mandate from a comment and posts its result as a comment.
  Replaced by: the coordinator's job to resolve a conflict; the worker's comments end.
  Precondition: the switch `records_decide`, in the one activation.
- `src/agent_cli/ingest.py:546`, `src/agent_cli/runner_worker.py:837` and `src/agent_cli/runner_worker.py:896`: a mention in a comment becomes a job of the command-line runner, which posts a review or a comment.
  Replaced by: nothing; a comment grants nothing in a repository the hub coordinates.
  Precondition: the switch `records_decide`, in the one activation.
- The script-owned coordinator of the command line queues review and comment activities (`review.post`, `comment.post`), posts them and reads them back for its checks and its report.
  At `src/agent_cli/coordinator_github.py:151`, `src/agent_cli/coordinator_a38.py:861`, `src/agent_cli/coordinator_lanes.py:3110`, `src/agent_cli/github_act.py:873`, `src/agent_cli/github_act.py:986`, `src/agent_cli/order_report.py:217`, `src/agent_cli/coordinator_checks.py:462`, `src/agent_cli/coordinator_checks.py:542` and `src/agent_cli/coordinator_runtime.py:1674`.
  Replaced by: the hub's coordinator mode and its records.
  Precondition: the switch `records_decide`, in the one activation.
- `src/agent_core/app.py:1159`: the legacy hub image posts a person's reply to an assigned issue; it is built only in the former repository of that image (`.github/workflows/agent-core-prd.yaml:20`).
  Its comment functions are at `src/agent_core/github.py:515` and `src/agent_core/github.py:527`.
  It writes what a person writes and stays.
- `scripts/measure_pr_process.py:323`: a person's measurement of the pull request process reads the review comments from public GitHub data.
  Replaced by: the records, read through the Agent API by a member.
  Precondition: the switch `records_decide`, in the one activation.

#### Readers and writers that stay

- `src/agent_hub/webhooks/deliveries.py:286`, `src/agent_hub/pulls/handoff.py:607`, `src/agent_hub/pulls/queue.py:45`, `src/agent_hub/pulls/reader.py:395` and `src/agent_hub/prflow/events.py:58`: an `issue_comment` delivery queues a read of its pull request, and the reader reads all its comments.
  They stay for what people write; no rule of the platform depends on a comment except those named in the section "What stays on GitHub".
- `scripts/probes/probelib/github_app.py:154`: a probe posts a comment with the App on a test repository to learn its rights.
  It stays; it writes no record about a pull request.
- `src/agent_hub/ghmirror/facts.py:260` and `src/agent_hub/ghmirror/store.py:158`: the mirror keeps every comment and the review its text holds.
  They stay; the review rows keep the comments posted before.
- `src/agent_runner/github/pulls.py:236` and `src/agent_runner/github/issues.py:255`: `github.get_pull_request` and `github.get_issue` give a session the comments.
  They stay; a session reads records through the platform.
- `src/agent_runner/github/events.py:44`: an `issue_comment` event reaches the devices and keeps nothing fresh.
  It stays.

### Other coordinated repositories

The lines are those of these commits: DFXswiss/app `e88dce57cac750d71524feadd96c942b944898ba`, DFXswiss/wallet-api `f4bad20624b4d38bc9efc77eb57f16523b294cd8`, DFXswiss/front-api `ef53aa651f3f0c4cbb2b5860f6c58c71b5c00844`, DFXswiss/packages `513268bf0ef0e1e69d3259619af75a86b41e4408` and DFXswiss/docs `ed56550ae6fbfc8b3a305ca6d32fa1604ced439a`.
Two private coordinated repositories are counted here and not named, and their places are described by kind.
Their comments end together, in the one activation; the repositories stand in the order of how much each has to change, least first.

The precondition of every repository is the step "The record decides": the approval gate `agent/approval` reads the review records and applies the keys of the repository's `.github/pr-guard.json` to them, and the hub's flow dispatches the workflows of `lifecycle.light_workflows` on the Review 1 record instead of the CI controller on the comment.
Each repository with places named below gets one pull request that changes those documents and tests.
It is prepared as a draft before the activation, reviewed, and merged once the production hub runs with the switches on (section "The one activation"); no switch of its own ends its comments.
A document or test is named by its file and the count of its lines that match `review (1 )?comment` in any case, also across a line break, at the commit named above.

#### DFXswiss/docs and one private repository

- DFXswiss/docs reads and writes no comment; its `.github/pr-guard.json` names only the enforced bases and those of auto-merge.
  `scripts/checks/ci-workflows.mjs:10` names the Review 1 comment in a code comment, which changes with the switch.
  Its comments end on the hub's side alone.
- One private repository has no workflow, no `.agent` and no scripts.
  Its comments end on the hub's side alone.

#### DFXswiss/packages

- Its light checks run on `pull_request`; nothing dispatches them and no workflow reads a comment.
- `.github/pr-guard.json:3`, `.github/pr-guard.json:5` and `.github/pr-guard.json:9`: the keys the guard applies, to records once the record decides.
- `CONTRIBUTING.md` (3: `CONTRIBUTING.md:540`, `CONTRIBUTING.md:549` and `CONTRIBUTING.md:553`) describes the review comments and the newest well-formed second review comment.
  Replaced by: the same rule stated for the review records.

#### DFXswiss/front-api

- It calls no comment API.
- `.github/workflows/test.yml` is dispatched after Review 1 (`.github/pr-guard.json:33` to `.github/pr-guard.json:35`).
  Replaced by: the hub's dispatch on the Review 1 record.
- The documents name the Review 1 comment: `CONTRIBUTING.md` (19), `REVIEW.md` (3: `REVIEW.md:28`, `REVIEW.md:34` and `REVIEW.md:35`), `docs/ci-runner-budget.md` (1) and the header `.github/workflows/test.yml:6`.
  `CONTRIBUTING.md:146` also names the review marker, and `CONTRIBUTING.md:214` says that no workflow has a comment trigger.
- `test/test-a38-guard.sh` (10) pins sentences of those documents word for word, for example at `test/test-a38-guard.sh:269`, `test/test-a38-guard.sh:271`, `test/test-a38-guard.sh:294`, `test/test-a38-guard.sh:346`, `test/test-a38-guard.sh:510` and `test/test-a38-guard.sh:513`.
  Replaced by: sentences that name the Review 1 record, changed together with the documents in one pull request.
  Its tests that forbid comment triggers stay, among them `test/test-a38-guard.sh:306`.
- `test/ci-workflows.js` (3: `test/ci-workflows.js:11`, `test/ci-workflows.js:272` and `test/ci-workflows.js:493`) names the Review 1 comment in the checks of the workflows.
  Replaced by: the same checks naming the Review 1 record, changed in the same pull request.

#### DFXswiss/wallet-api

- `.github/workflows/wallet-api-ci.yml` is dispatched after Review 1 (`.github/pr-guard.json:18`).
  Replaced by: the hub's dispatch on the Review 1 record.
- The documents name the Review 1 comment: `CONTRIBUTING.md` (21, with its definition at `CONTRIBUTING.md:746`), `REVIEW.md` (1: `REVIEW.md:26`) and the header `.github/workflows/wallet-api-ci.yml:4`.
- The tests pin those sentences: `test/workflow-ci-start-rule.spec.ts` (7, among them `test/workflow-ci-start-rule.spec.ts:163` to `test/workflow-ci-start-rule.spec.ts:170`), `test/workflow-ci-rule.fixtures.ts` (4) and `test/ci-workflows.fixtures.ts` (1).
  Replaced by: the Review 1 record, changed together with the documents in one pull request.
- `.github/workflows/auto-release-pr.yaml:58` and `.github/workflows/auto-release-pr.yaml:83`: the release automation closes a stray or foreign release pull request with a comment as `github-actions[bot]`, and nothing reads it.
  It is no record of the platform but the repository's own automation, so it may stay and is no precondition.
- The release gate reads release records people write by hand and posts the statuses `release gate / <suite>` per heavy suite, `release gate / release review`, `release gate / Cloudflare security review` and `release gate`.
  At `.github/workflows/release-gate-main.yml:53`, `.github/workflows/release-gate-main.yml:70`, `.github/workflows/release-gate-main.yml:76`, `scripts/release-gate-main.sh:92` and `scripts/release-gate-main.sh:340`, pinned by `test/release-gate-main.spec.ts`.
  It stays (section "What stays on GitHub").

#### DFXswiss/app

- `.github/workflows/pr.yml` is dispatched after Review 1 (`.github/pr-guard.json:26`).
  Replaced by: the hub's dispatch on the Review 1 record.
- The review bot writes a sticky comment as `github-actions[bot]` on a manual start, and nothing reads it; the release gate counts the bot's run by its name.
  At `.github/workflows/pr-review-bot.yml:148` to `.github/workflows/pr-review-bot.yml:220`, with `.github/workflows/pr-review-bot.yml:196`, `.github/workflows/pr-review-bot.yml:207` and `.github/workflows/pr-review-bot.yml:214`, and `scripts/checks/pr-review-bot-comment.mjs:8` and `scripts/checks/pr-review-bot-comment.mjs:125`.
  Replaced by: the step summary of the run; the permission `pull-requests: write` goes.
  Precondition: none of the platform; it can switch at any time, independent of this order.
- The documents name the Review 1 comment: `CONTRIBUTING.md` (28, of which 17 lines hold the words `Review 1 comment` on one line), `docs/ci-runner-budget.md` (3), `docs/test-architecture.md` (1), `scripts/checks/ci-workflows.mjs` (1), and `.github/workflows/pr.yml:6` and `.github/workflows/pr.yml:12`.
- `scripts/checks/ci-start-rule.test.mjs` (15) pins them, with the fixtures at `scripts/checks/ci-start-rule.test.mjs:878` to `scripts/checks/ci-start-rule.test.mjs:898`.
  Replaced by: the Review 1 record, changed together with the documents in one pull request.
- The release gate reads release records people write by hand and posts the statuses `release gate / <suite>` per heavy suite, `release gate / release review`, `release gate / Cloudflare security review` and `release gate`.
  At `.github/workflows/release-gate-main.yml:118`, `.github/workflows/release-gate-main.yml:138`, `.github/workflows/release-gate-main.yml:457` and `.github/workflows/release-gate-main.yml:516`, described at `CONTRIBUTING.md:2830` and tested by `scripts/checks/release-gate.test.mjs`.
  It stays (section "What stays on GitHub").

#### DFXswiss/agent

- DFXswiss/agent restates its documents and the rules every session gets by the switch `records_decide` in a pull request of its own before the activation (section "The one activation", precondition 2).
  Its CI gate workflow and the rules every session gets end with its comments.
  It has no heavy GitHub suites ([ADR-4554](adr/4554-no-workflow-runs-a-heavy-suite.md)), so they need no action of this concept.
  It needs the start of checks as a platform action only while the CI controller runs its `.agent/ci.json`, because there the checks start by `/agent-ci run`.
  Its entries stand in the subsection "DFXswiss/agent" above.

#### One private repository with the most to change

- Three light workflows are dispatched after Review 1.
  Replaced by: the hub's dispatch on the Review 1 record.
- A review bot workflow writes, updates and deletes a marked sticky comment, and nothing reads it.
  Replaced by: the step summary of the run, as in DFXswiss/app; it can switch at any time, independent of this order.
- A release gate reads the statuses the hub writes (section "How a release gate learns the result"); it has no comment trigger, and a person starts it again.
  It stays (section "What stays on GitHub").
- The comment command `/agent-ci run` starts light checks of its `.agent/ci.json` through the CI controller; a heavy one starts by nothing ([ADR-4552](adr/4552-no-heavy-check-runs-in-the-ci.md)).
  Replaced by: the start of checks as a platform action (section "Order of the work").
- It has the largest set of tests that pin the start rule of its checks to the Review 1 comment.
  Replaced by: tests that pin it to the Review 1 record, changed in its pull request of the activation.

## What must be shown when it is built

Nothing is compared in operation, so the proof comes before the activation, by tests on the head of `develop`.

- The whole path with all switches on: a review given as a record, the light checks started on the Review 1 record, Review 2 as a record, the stored decision, and the merge, with no comment asked for, posted or read.
- The same path with all switches off behaves as today, with the comments.
- A pull request open at the activation with only review comments counts no review until its reviews are records at its current head, and its page shows the one sentence of the section "What follows a record instead of a comment".
- No answer of the Agent API carries `counts.agreement`, and nothing compares a comment with a record.
- For every new call, its statements and its timing test within the maximum of its endpoint.
- A review whose only findings are to-dos lets the pull request merge and leaves the task open with exactly those to-dos.
- A review with one merge blocker holds the merge, and the stored decision names it.
- A merge blocker without a harm is refused.
- A second review record of the same run and head is refused.
- A to-do claimed as done and found not done is open again.
- With all switches on, a full pull request from creation to merge makes no comment request to GitHub, counted by the hub's own request counter.
- The link line is the first line after creation and after every change of the text.
