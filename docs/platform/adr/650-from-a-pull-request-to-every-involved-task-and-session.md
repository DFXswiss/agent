# ADR-650: From a pull request to every task and session involved in it

Status: Accepted (2026-12-04); amends [ADR-014](014-pull-request-model-deferred.md) and
[ADR-084](084-fix-conflicts-by-merge-commit.md) section 1; section 3 amended by
[ADR-930](930-who-made-a-pull-request-in-one-read.md) (2026-12-11: every tag in one read, with the person and the title)
Amended by [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) §6 (2026-12-14, rule E-83): a device's involvement row of a core repository also carries the repository and number in the clear (`pull`, only for a repository of `GET /v1/device/core-repos`), and the hub writes the pull request's task link `core_pull_task`; every other row stays opaque as decided here.
Its responsible task follows the rule of ADR-1137 §6 (the owner's requirement of 2026-12-14, point 3, with the conflict watch's working roles of ADR-608): the open creator, else the newest open task with a row in a working role (`WORKING_ROLES`, never a `read` row alone), else the closed creator, else the title's task.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §2: a runner device of the platform loses the workgroup key with P7, so who tags, seals and registers the involvement rows from then on is part of open decision D-538-3 (recommendation: the central executor, which runs the GitHub operations from P4); until then the runner does it as decided here.
Amended by [ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md) (2026-12-14): its section 3 names the responsible task of a pull request from the task links (`created`, else the last pusher), the task the hub's order to fix a conflict goes to.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: Every platform operation that touches a pull request is recorded at the hub as an opaque involvement row - the pull request's tag, the acting task and session, the role and the hub's time of the operation's end, with the sealed body of a link - and the runners register the operations of their stores once, the older ones too.
  `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` gives the link, every row and every task with its main sessions and subagents; `agent-platform pr show` and the row of the web's "Pull requests" views show them.
  A pull request no platform session touched says so; a person links it with `pr link`.

The owner, 2026-12-04: "gibt es über die API eine Möglichkeit, ganz einfach vom Pull-Request auf die involvierten
Sessions und die involvierten Tasks zu kommen.
Falls nicht, wäre das ein Bug, das muss zwingend angeboten werden."
(Numbered after its pull request, `adr/README.md`.)

## Context

A pull request led to at most one task: `hub.pr_link` holds one row per tag (ADR-084 section 1), written by the device
after `github.create_pull_request` or by a person.
Measured on 2026-12-04 with the agent tool:

- `pr show DFXswiss/agent#544` listed one link (the task that opened it).
  Three tasks worked on #544, each with review
  subagents; the two that continued it had only `github.get_pull_request`, `github.merge_base`, `github.commit` and
  `github.push` operations and were invisible from the pull request.
- `pr show DFXswiss/agent#614` listed nothing: it was pushed by a session outside the platform, and nothing said so.

The hub cannot read which pull request an operation names: its parameters and results are sealed events (ADR-003,
ADR-014).
For the core repositories [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 6 (rule E-83, 2026-12-14) decides that the device names their repository and number in the clear (amendment in section 1).
Only a device (which executed the operation) and a member (who holds the workgroup key) can.

## Decision

### 1. One row per operation that touched a pull request (`hub.pr_involvement`)

A row is `(id, wg_id, epoch, tag, task_id, session_id | user_id, role, sealed, at)`: the tag of the pull request under
an epoch of the workgroup (the HMAC of 04-crypto.md section 4.11, like a link), the sealed body of section 4.11a bound
to the row's workgroup, epoch, tag, task and origin, the role and the time.
There is no foreign key to `pr_link`: a
pull request a session commented on or pushed to without opening it has no link and is still involved.
Rows go with
their task.

- Operation: `github.create_pull_request`
  - Role: `created`; `adopted` when it found the pull request open already (`result.existing`, CI-02) - none when its own session created it (CI-02 D-12)
- Operation: `github.push`, `github.rebase` (the pull request of the branch)
  - Role: `pushed`, `rebased`
- Operation: `github.merge_base` (not when it found the branch up to date)
  - Role: `resolved_conflicts`
- Operation: `github.comment`
  - Role: `reviewed` for an A38 review comment, else `commented`
- Operation: `review.verdict`
  - Role: `reviewed`
- Operation: `github.update_pull_request`, `github.merge`
  - Role: `updated`, `merged`
- Operation: `github.get_pull_request`, `github.list_commits`, `github.list_reviews` (once per session; outside the core repositories every `github.get_pull_request` that showed a head, [ADR-4405](4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md))
  - Role: `read`
- Operation: a person asks the task (`pr fix-conflicts`, "Fix conflicts")
  - Role: `asked`

The device registers its row with `POST /v1/device/pr-involvement {session_id, operation_id, epoch, tag, role,
sealed}` (`device:session`, a subagent's session too).
Amended 2026-12-14 (rule E-83): [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 6 decides that for a pull request of a core repository (the list the device is to read from `GET /v1/device/core-repos`) the request also carries `pull: {repo, number}` in the clear.
By that decision the hub writes the row as before and the pull request's task also into `hub.core_pull_task`; for every other repository the request stays as above, with the sealed tag only.
The request described above is the one built until the implementation of ADR-1137 section 6 lands.
Amended 2026-12-22 (ADR-1316 D-2, contracts/changes/PR-LINK-PULLS.md): `GET /v1/device/core-repos` also names every repository the core organization's installation reaches, so the device sends `pull` for those rows too.
The hub writes `hub.core_pull_task` only for a listed coordinated core repository, and keeps every sent `pull` with the row's tag in `hub.pr_link_pull`, so a closed task's link of it leaves the open list once the pull request ended; a row of a repository outside the list of `GET /v1/device/core-repos` stays opaque.
The row's ID is the operation's: the hub checks that the
operation is the session's, `succeeded` and of a type that allows the role, and takes the time of its end from
`hub.operation` - no device clock.
An operation whose end has not reached the hub yet is `404` (retried).
A person's
`asked` row comes with `POST /v1/workgroups/{wg}/pr-involvement` (`wg:write`, the workgroup's current epoch, an ID of
the client's).
Both are audited `pr.involved {epoch, role}`.

### 2. The runner registers every operation once (`agent_runner.contexts.involvement`)

The `contexts` task registers each succeeded operation of the table above that has no row in
`runner.context_pr_involvement` yet, oldest first.
That is also the back-fill: after the update every device registers
the operations it ever executed, so #544 gets its three tasks and their subagents from the devices that ran them.
A
push or rebase names a branch: its pull request is the one an operation of the same task on the device names with that
head (opened, read or merged into); a push waits for it up to two days (the first push of a task comes before its pull
request).
Only then an operation of another task counts, by the same rule (addendum of 2026-12-30), so a branch name used
again never gives a new task's push to an old pull request; without one the push is skipped.

### 3. Reading (`GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}`, `wg:read`)

Amended by [ADR-930](930-who-made-a-pull-request-in-one-read.md): the agent tool asks every tag of a pull request in
one read, `GET /v1/me/pr-involvement`, which answers this route's answer per tag plus each task's number, owner,
person and sealed title; the route below stays and is the tool's way to an older hub.

The answer is `{link, involved, truncated, tasks, tasks_truncated}`: the link as `GET .../pr-links/{epoch}/{tag}`
answers it (or null), every row oldest first and every task the rows name with its state and its sessions - main
sessions and the subagents under them, with parent, depth, state and model.
A tag with neither link nor row answers
the empty form, so a `404` means a hub without the route (the tool then reads the link alone).
Each list is bounded
and says when it is cut (`truncated`, `tasks_truncated`, `sessions_truncated`); the tool and the web show that.
A reader sees only workgroups they may read: the rows are per workgroup, and a pull request has another tag in each.

`agent-platform pr show` reads it under every epoch the user holds of every readable workgroup, opens each row, and
answers `involved {tasks, entries, platform, note}`: per task its title, roles, times, the people who asked it and its
sessions with their own roles; per entry the commits a push or rebase brought (from its verified `operation.result`
event), the number of a review within its task and whether a push came after a review (a fix of findings).
Without
any platform task `platform` is false and `note` says how a person links it (`pr link`), after which `pr show` shows
the link as `linked`.
The web's pull-request row has "Who worked on it" with the same tasks, sessions and roles.

From a task to its pull requests stays `pr list --task` and the task's "Pull requests" tab.

## Alternatives

- **A second row per pull request in `pr_link`**: its primary key is the tag; the first task keeps it and every reader
  (attention, completion, the conflict watch) treats a link as "the task's pull request".
  Involvement is a different
  fact and does not change who owns the pull request.
- **Extend `GET .../pr-links/{epoch}/{tag}`**: its `404` means "not linked", which `pr link`, `pr unlink` and
  `pr fix-conflicts` rely on, and a pull request without a link must still show its involvement.
  The new route carries
  the link as well, so `pr show` makes one request per workgroup epoch, as before.
- **Derive it in the client from every task's operations**: a member would have to open the operations of every task
  of every workgroup to answer one pull request.
  The hub's opaque index answers it in one request per workgroup epoch.

## Consequences

- Hub migration `0081_pr_involvement`, runner migration `0071_pr_involvement`, the audit action `pr.involved` and the
  read audit `read.workgroup.pr_involvement`.
- Every device sends one request per past operation of the table above once after its update, at most 50 per round of
  the `contexts` task (every 15 s).
- Pushes a device cannot tie to a pull request (no operation of it names the branch's pull request) stay invisible;
  a person still sees the task through `pr link`.

## Addendum (2026-12-30, Review 1 of #4461): the pull request of the push's own time

Section 2 named, for another task's operation, "the one nearest in time to the push"; that rule is replaced.
A push or rebase names the pull request of its branch at its own time, by one rule for the task's own operations and,
after the wait, for those of other tasks, in the core repositories and outside them, with the hub's switch for pull
requests outside them on or off (`contexts.store.pull_of_branch`):

- A candidate is a pull request an operation of the scope names with the branch (opened, read, merged into); it is
  judged with every row of the device that names it, of any task.
  A repository made anew numbers from 1 again: rows of one number before and from a creation that did not find it open
  (which opened a new pull request then), and rows that name two IDs of a pull request, two head branches or two IDs
  of the head's repository, are two pull requests, joined only by these facts.
  The pull requests of one number follow each other in time: from the first row that proves the next one, begun after
  the older one's last proof, the older one is over for every later push (rows that interleave show no order, so a
  newer one that interleaves with it does not end it), and a newer one not known opened counts for no push before the
  last proof of the one before it; a row
  without an ID that names no branch, or a branch both name, belongs to the one whose time it lies in.
  A closing without an ID or a branch counts against every pull request of its number that may be open then (Review 2
  of #4461, addendum below), since no link is better than a wrong one, and a reopening or a read that says open
  without them counts for the same ones.
  That a repository known replaced (another ID of its own head repository) also ends its older pull requests of other
  numbers does not follow from this rule and is not part of it.
- Never one merged at or before the push (a merge is final), nor one whose newest known state at the push is closed,
  unless the device itself opened it again later (`github.update_issue`); such a one counts as opened then.
  A merge preparation, which GitHub refuses for a closed pull request, or a creation that found it open proves it open
  at its time, never since when.
- First the candidates that could be open at the push: the newest row of the scope at or before it; then those
  opened (or opened again) after it, by that moment alone, the first one.
- The repository of the head only excludes (an ID or a name of another repository); a pull request of which nothing
  of the head is known counts only while no candidate fits by an ID or a name.
  A commit decides nothing.
- Unchanged from `develop` and not part of this addendum: the rows of other tasks on the same device count without
  regard to their workgroup, and runner migration `20261230062000_operation_pull_branch` builds its two indexes with a
  plain `CREATE INDEX` at the runner's start, as `20261224091000_operation_pull_state` does.

## Addendum (2026-12-30, Review 2 of #4461): a closing and a long history

- Rows of one number that interleave in time (a read of the old pull request from the cache between reads of the new
  one, or an adoption stored without an ID of its head's repository between reads that name one) are two groups that
  do not follow each other, and no row tells which of them a closing without an ID or a branch closed.
  Such a closing counts against every pull request of its number that may be open then: each begun by then that no
  newer one ended before it, and, as before, a newer one not known opened after the older one's last proof.
  A link once registered is not looked at again, so where the rows do not decide, no link is better than a wrong one:
  the push waits for, and takes, the pull request opened next, else it is skipped.
  Interleaved groups without a closing (#544: a fork's adoption between reads of the upstream head) stay one after the
  other as before: neither ends the other.
  A reopening of the device, or a read that says open, without an ID or a branch reaches exactly the pull requests a
  closing at that moment would (Review 1 of #4532): otherwise a closing reached both groups and the reopening only the
  one begun last, and the open one took no push.
  It never opens one again that is known merged (a merge stays final) or over (one a newer one ended by then is not
  among them).
- The rows of a number are read bounded, without changing the answer: up to `store.ENOUGH` closings, reads and merge
  preparations of a number as they are; a number with more as its classes (type, branch, state, ID of the head's
  repository, task), the first and the last row of each class in each stretch of time between the moments the rule
  compares with: the openings (creations that did not find it open) and the push, and for rows that name no branch or
  no ID of the head's repository also the moment each pull request of the number begins (when the one before it ends)
  and its last proof.
  The first and the last row of each class between the openings already tell these moments, so the second read cuts
  only there, never at the time of every row found, whose count grows with the rows (Review 1 of #4532: the steps
  of the index grew with the square of the classes).
  An adoption is no cut: its time counts only through the first and the last proof of its pull request and the newest
  state at the push, which these rows keep (the steps grew with the classes times the creations).
  The bound of these steps is stated in the addendum of 2026-12-31: they grow with the classes times the openings and
  with the classes placed by time times the pull requests of the number, not linearly in the classes alone.
  A row in the middle of such a stretch is placed like the first and the last of its class there and tells nothing they
  do not.
  Runner migration `20261230131500_operation_pull_seen` adds the indexes `operation_pull_named` and
  `operation_pull_seen` for it, with a plain `CREATE INDEX` as the migrations before it.
- Remaining undecidable: which of two interleaved pull requests a closing closed; the rule closes both and links
  nothing rather than a wrong one, so a push to the one still open after such a closing waits for a pull request opened
  later or is skipped.
  Creations of a number (openings and adoptions) are still read in full: each is one creating call of a session.

## Addendum (2026-12-31, follow-up of #4532): every row of a pull request, and the bound of the reads

- The order of the pull requests of a number and their recorded outcomes stay develop's rule: only the next pull
  request ends or delays one, and a recorded merge or closing counts only for the group of its creation.
  This pull request tried two extensions and the reviews found, in three rounds, histories where each did worse than
  develop; after the reviews at da68f602, aa886eec took both out, not refined.
  The first let a pull request that is not the neighbour end or delay an older one whose facts it contradicts; a read
  of the old pull request from the response cache, after the new one of its number began, then ended or delayed the
  new one, and the push went to a later pull request instead of the open #1.
  The second spread a recorded merge to the other groups of its part; with GitHub's clock ahead of the runner's, the
  merge of the old repository's pull request reached the group of the new repository's #1, which then gave no
  candidate.
  Two older gaps they closed stay open, as on develop, pinned by
  `test_involvement.test_every_row_of_a_pull_request_counts_for_all_of_it`: (a) the merge of an adoption stored
  without the ID of its head's repository, between reads that name one, reaches only the adoption's group, so the
  reads' group of the merged pull request takes a later push; (b) a third pull request of a number ends only the one
  next to it, so where the two before it interleave the older one stays open, and a newer one not known opened may
  take a push made before it began.
  The histories of the reviews are tests with develop's answer
  (`test_involvement.test_the_histories_of_the_reviews_at_da68f602_answer_as_on_develop`).
- The session's own pull request found again after a lost answer (`github.create_pull_request` without `existing`)
  keeps develop's rule: the creation that found it counts as its opening at its row, like any creation that did not
  find its pull request open, and a creation that names GitHub's ID of a pull request an earlier opening of the number
  named counts so too.
  This pull request tried to place such an opening otherwise - first as no opening at all, then at GitHub's
  `created_at` with an allowance of 30 s for the two clocks - and Review 2 found in each round a history where develop
  gives the true pull request and that placement a wrong one: the pull request found again counted as possibly open
  at a push made before it was opened; a closing that names no branch of the old pull request of the number, in a
  repository made anew, ruled out the new one found again before its opening was consulted; and an opening of
  unknown order turned the task's own pull request into no link, after which the delayed resolution took another
  task's pull request.
  Review 1 found the same for a sole candidate: opened by GitHub 5 s after the push and found again later, it lay
  within the allowance and gave no link, and after the two days of the delayed resolution (`contexts.involvement`)
  that no link read as "the task names none", so another task's pull request of the branch took the push and its
  author evidence; the earlier text of this addendum, which called that outcome no link, was false once the two days
  were over.
  Opening a pull request within seconds of a push is the normal order of work, so no allowance excuses losing it.
  The opening of a pull request found again lies before the row that found it, and every placement before that row
  joins it with rows and states of the number the device cannot tell apart, so this addendum takes that part out:
  the rows found again are judged by develop's rule, the result keeps no `found_again` and no `opened_at`, and a
  pull request found again splits its rows at the row that found it, as on develop.
  The rule refuses no candidate for an unknown order of openings, so the delayed resolution asks other tasks only
  where no row of the task's own names a candidate, as on develop.
  `tests/platform/runner/contexts/test_pull_of_branch_table.py`
  (`test_the_rule_never_does_worse_than_develop_over_generated_histories`) compares the rule with develop's own, a
  true copy of its statements and functions (`develop_pull.py`), over generated histories: creations at the opening,
  recovered with and without `opened_at`, adopted or unseen, with and without the IDs of the pull request and of its
  head's repository, their outcomes `merged` and `closed`, closings and reopenings without a branch, reads as an
  issue and as a pull request, merge preparations, another branch under the same number, a repository made anew, two
  tasks, the delayed resolution, pushes with and without the ID of their repository, exactly 30 s around an opening or
  a recovery, and since the reviews at da68f602 reads of the old pull request from the cache after the new one of its
  number began, outcomes recorded of adoptions and outcomes recorded by GitHub's clock up to 30 s ahead of the
  runner's.
  The rule answers every push as develop does; the test fails on any other answer.
  `pull_of_branch` judges by develop's rule unchanged (`_spans`, `_pulls`, `_joined`, `_judged`, `_fits`); what this
  addendum changes there is how the rows are read: the bounded reads of a number below, in statements of at most
  `store._BATCH` pairs, and one snapshot of the store per push or rebase (`store.snapshot`).
  Since #5626 equal times have one order.
  Pull requests of one number that began at the same moment follow each other by what identifies them, then by their last proof, then by their facts: first those known by a creation or an adoption alone, then those an observation names with an ID, last those known by their branch alone (`store._known_by`).
  In the same place the lower number comes first, then the one that began first.
  Outside `pull_of_branch` it changes the comparison of IDs for a session's own creations (`OWN_CREATION`,
  `settle_own_adoptions`) and `store.read_before`, which tell the new #1 of a repository made anew from the old #1.
- The bound of the reads of a number with more than `store.ENOUGH` closings, reads and merge preparations (Review 2 of
  #4532: the statement "linear in the classes" was false).
  The steps of the index are at most two per class and stretch of time: for every class the stretches between the K
  openings of the number and the push (2K + 3), and for the classes placed by time also between the beginnings and
  last proofs of the P pull requests of the number by their facts (2(K + 2P) + 3).
  A row that names no branch and no ID of the head's repository (a closing, a reopening, a read of an issue) is read
  without its task, by type and state (index `operation_pull_unnamed`, runner migration
  `20261230234500_operation_pull_unnamed`): it is never a row of the scope, proves no fact, and the rule reads of it
  only its time, type and state, so such rows of any number of tasks are at most ten classes in the reads of the
  stretches.
  `_CLASSES` still finds the classes with their task: it takes two steps of the index for every type, state and task
  of these rows (the first row of a class and its last one), so its steps grow with the tasks that made such rows of
  the number, up to ten classes for each task, before they are merged; its rows are the classes, never the rows.
  Before, N reads of one number on N heads (N pull requests one after the other, no opening) and such reads of N tasks
  spread over them cost about 16N² steps (2N classes, 4N stretches, two steps each); now about 25N (two classes in
  those stretches, the N reads on a head each in three, and the two steps of `_CLASSES` for each class of each task).
  A read that names a branch without an ID of its head's repository keeps its task in its class (a row of the scope
  names the branch), so these classes still count times the pull requests of the number: the steps of the reads of
  the stretches grow with the classes times the openings and with these classes times the pull requests by their
  facts, never with the tasks of the rows that name neither; those of `_CLASSES` grow with the classes of every task.
  The timing fixture `tests/platform/runner/contexts/test_pull_of_branch_timing.py` measures that shape (`UNNAMED`)
  and the shapes with every creation an opening (`OPENINGS`).
- A pair of a class and a stretch is asked only where the stretch overlaps the time from the first to the last row of
  the class, which `_CLASSES` reads with the class (one more step each).
  The pairs are made one after another and read in statements of at most `store._BATCH` pairs: that bounds one
  statement, not the work of the call, which grows as stated above with the distinct spans of the number; more pairs
  take more statements.
- One snapshot: the resolution of a push or rebase, both task scopes and every statement of the reads above, runs in
  one transaction at `REPEATABLE READ` (`store.snapshot`).
  Under `READ COMMITTED` a row committed between `_CLASSES` and the read of the stretches was seen by the second but
  its class not by the first, so the rule could take a pull request open that no state of the store showed open.
- A row that two pull requests of a number may hold (a read without an ID or a branch, or with a branch both name,
  placed by time) counts whole for each one that may be open then, as on develop.
  This pull request first gave each but the one whose time it lies in only the state of such a row (finding A of the
  review of #4532), and Review 1 of #4598 at 1ab81b29 found a history where develop gives the true pull request and
  that repair a later one: the new #1 of a repository made anew, open at the push and named by the task only through
  such a read, lost the push to the task's #2 opened after it; so that repair is taken out.
- The session's own creation (`OWN_CREATION`, CI-02 D-12) requires equal immutable IDs where both rows name one: the
  ID of the pull request and the ID of its head's repository.
  The read a session made before (`read_before`) compares the ID of the head's repository and the head branch, each
  where both rows name one, and not the ID of the pull request: no read it compares names that ID
  (`github.get_pull_request`, `github.list_commits` and `github.list_reviews` answer without it), so the comparison
  could never apply; the follow-up of #4598 left it out rather than widen three answers of the API.
  Where the session read one of another ID or branch before, a read that does not name that fact (a list of commits or
  reviews names none) may be of that other pull request, so it does not count as a read of this one; only one that
  names the same ID or branch does.
  Name and number alone took the new #1 of a repository made anew under the same name for the session's own old #1:
  its adoption was settled without a registration, its link stayed sealed as created, and the merge owner's exemption
  lost the adoption that should deny it.
  The CI controller's question which session created a pull request (`ci.area.Area.pull`) compares the ID of the pull
  request in the same way since the follow-up of #4598: the controller names GitHub's ID of each open pull request
  (`pull_id`) and a creation whose result names another ID does not count.
  The hub's links (`ci.links.HubPulls`) name repository and number only: a link of a session whose creation on this
  device names another ID does not count either, and a link of a session on another device is taken as before.
  A creation found again after a lost answer is the session's own only by the author and time window of
  `github.pulls._own`, and since the follow-up of #4598 only while no other session of this device may have opened it
  for the same repository, head and base.
  Since the follow-up of #5010 both are answered by what was sent (`operations.creations`, `runner.creation_post`): the
  device keeps every `POST` before it leaves and how it ended, so the final result of an operation is no evidence about
  an earlier `POST` of it, and an operation without a `POST` claims and excludes nothing.
  A find another session's `POST` may have opened is undecided: it names those rows, is registered as `adopted` at once
  (the hub links it with that row, ADR-608; the device's own registration of the link waits for the decision as long as
  that of every adopted link, `store.ADOPTED_WAIT_S`), and becomes the session's
  creation as soon as each of them is known to have opened nothing or another pull request.
  The same operation is then registered again as `created`; the hub takes that one change of a role (03-api.md,
  `POST /v1/device/pr-involvement`), so nobody waits for the decision to know that the session works on it.
  Otherwise two sessions racing on one head could both end as adopters, or one could claim the creation of the other.
  A session of the same GitHub account on another device is not seen there.
  Of several finds of one session one alone is its creation, whether it was decided at once or later: the result is
  stored and compared under one lock (`operations.creations.keep_one`, follow-up of #5101).
