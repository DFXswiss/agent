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
  The pull requests of one number follow each other in time: from the first row that proves the newer one, the older
  one is over for every later push (where no row proves the older one after it; rows that interleave show no order), and a newer one not known opened counts for no push before the older one's last
  proof; a row without an ID that names no branch, or a branch both name, belongs to the one whose time it lies in.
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
  only there, never at the time of every row found, whose count grows with the classes (Review 1 of #4532: the steps
  of the index grew with the square of the classes).
  An adoption is no cut: its time counts only through the first and the last proof of its pull request and the newest
  state at the push, which these rows keep (the steps grew with the classes times the creations).
  A row in the middle of such a stretch is placed like the first and the last of its class there and tells nothing they
  do not.
  Runner migration `20261230131500_operation_pull_seen` adds the indexes `operation_pull_named` and
  `operation_pull_seen` for it, with a plain `CREATE INDEX` as the migrations before it.
- Remaining undecidable: which of two interleaved pull requests a closing closed; the rule closes both and links
  nothing rather than a wrong one, so a push to the one still open after such a closing waits for a pull request opened
  later or is skipped.
  Creations of a number (openings and adoptions) are still read in full: each is one creating call of a session.
