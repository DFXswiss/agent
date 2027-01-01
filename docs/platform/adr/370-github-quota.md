# ADR-370: GitHub's request quota - measured, asked once, waited for

Status: Accepted (2026-12-01); the App part of section 6 decided by
[ADR-681](681-github-app-company-identity.md) (2026-12-05): each team organization's own GitHub App, for every
`github.*` type, not one platform App for reads.
Superseded in part by [ADR-798](798-github-limit-never-holds-up-work.md) (2026-12-08): the reserve of background work
is 30 %, reads keep 5 % for writes, a session gets its fair share below 50 % (§4), the repository and a commit's checks
are given again while fresh and the same read is sent once (§2), and `git` over HTTPS and GraphQL are judged there.
Amended by [ADR-809](809-github-quota-installation-cache-inline-merges-graphql-rounds.md) (2026-12-08): the kept
answers and archives of a GitHub App's installation tokens are keyed by the App, the installation, the repository and
the permission set, which every token of that key shares (§2).
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): the quota of a GitHub account is counted and measured by the central executor that runs the operations and the branch keeper's reads, not by a runner device of the platform (§2, §4, P4); devices of an organization keep this decision until D-538-1 (§6).
Amended 2026-12-15 by rule E-88 ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md) §3, P8 and P9; ADR-538 §4b points 6 and 7, pull request #1320): the keeper's reads and the outcome reads are coordination on the hub with its own budget; the central executor counts only the quota of the operations it runs.
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper is gone, so no keeper round waits below the reserve or skips while an operation waits for GitHub (§4);
the conflict watch (and the moved-target check until ADR-1316 P9b) read in its place under the meter type `keeper`, and at a low quota (`client.low()`) the watch skips a link for the round (`checking`, reason `quota`) instead of waiting, as ADR-798's status line says.
`Pipeline.github_waiting` was removed with its only caller, the keeper (`skipped reason=github_waiting`).
Superseded in part on 2026-12-26 by rule [E-96](../KONZEPT.md#e-96) ([ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md)): a runner device only hosts Lima VMs and looks the same after every one of them, so no archive is kept on it (§2, "Archives" and "Contents of a merge").
Every `github.checkout` downloads its commit into the scratch directory of the operation (one counted request, where a kept archive cost none), and a merge that misses more than 20 contents downloads the archive of the base, then of the head.
The rule of 2026-12-01 this decision quotes named no scarcity of storage; the rule of 2026-12-26 is the later one and decides what lies on a device.
A cache of archives, should the meter show that it is needed, belongs to the central executor (ADR-538 P4).
Amended on 2026-12-26 (#3055 and #3066, last addendum): Git data - refs, commits, trees, contents, archives and comparisons - travels over the Git protocol, which GitHub does not count, and REST is the way back (§2).

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: The GitHub account every session works through used up its REST quota within an hour on 2026-12-01, and then every GitHub step of every task failed with `upstream_error`.
  The runner now counts every GitHub request by type of work, endpoint, outcome and session and shows it in the monitoring; asks GitHub only for what may have changed (objects named by their SHA once, everything else with `If-None-Match`, whose `304` GitHub does not count); downloads a commit's archive once and keeps it;
  reads many missing contents of a merge from the base's kept archive instead of one by one; keeps one rate gate per GitHub account and resource; holds a step whose quota is used up until the reset instead of failing it; and lets the branch keeper wait while less than 20 % of the quota is left.
  Accounts other than the shared one are proposed, not built

Implements HOT-52 with the owner's rule of 2026-12-01: „wir haben genug speicher und rechenkapazität, es gibt keine
knappheit, wenn es irgendwo zu überlastungen kommt dann ist es ein bug".
Builds on ADR-015 (REST, no `git` binary),
ADR-066 (held GitHub operations), ADR-078 (GitHub identities), ADR-084 and ADR-352 (merges, slots, branch keeper,
HOT-43) and the file work outside the event loop of HOT-49 (`bulkio`).

## Context

Measured on 2026-12-01 at 19:08 UTC with `GET /rate_limit` for the account all sessions work through: `core` 0 of
5 000, reset at 19:34 UTC; `graphql` 4 974 of 5 000.
About 25 sessions ran, 14 of them had just been started.

In the runner log of 18:11 to 19:09 UTC: 92 operations `rejected` with `upstream_error` ("GitHub is not answering
right now", "The repository could not be checked at GitHub"; HOT-42 stopped at its push, a wallet-api task at
`github.merge_base`), 79 keeper rounds failed with `GitHubError`, 26 × `runner.quota rate_limited`; 535 checkouts,
25 × `heavy_wait what=checkout`, 56 merge bases.

What the code did per step (REST requests against `core`; counted again in the tests of this change against the
GitHub double):

| Step | Before | After, first time | After, again or unchanged |
|---|---|---|---|
| `GET /user` of the identity check (ADR-078 §4) | once per record version and daemon | the same | the same |
| `github.checkout` | 3: repository, ref, tarball | 3 | 0: two `304`, the kept archive |
| `github.merge_base` pre-check | 6: repository, pull request, base tip, compare, head commit and tree | 6 | `304` for what did not change |
| `github.merge_base` executor | 6 trees and commits, plus one `GET /git/blobs` per missing content (up to 1 000) | 4 (the head's are kept), plus at most 20 contents or one archive | 0 for trees and the archive of a base tip read before |
| keeper, per pull request and round (every 2 min) | 1 (base unchanged) or 3 (base moved, already reported) | the same | 0: `304` |
| keeper merge after a moved base | trees, one read per content, the merge commit | trees, the kept base archive, the merge commit | - |

For the hour above that is 535 × 3 = 1 605 requests for checkouts alone, 56 × (12 + contents) for merge bases, and for
every open pull request of a task up to 90 per hour from the keeper - while most of them asked for the same commit of
`develop` again.
Three causes made the end of the quota fatal: a pre-check turned any GitHub failure into
`upstream_error` at once (pre-checks are not retried), an executor stopped retrying after a `retry_after` above 60 s,
and the keeper went on polling while people waited.
The rate gate was kept per person, although all records of the
platform used the same GitHub account.

## Decision

### 1. Measure (`github.quota`)

- **Meter**: every request is counted by the type of work (the operation type, `keeper`, else `other`), its endpoint
  (method and path with repository, names, numbers and SHAs replaced: a small, fixed set of labels) and its outcome
  (`counted`, `not_modified`, `cached`), and the counted requests per session.
- **Budgets**: every answer updates the account's budget of its resource (`core`, `graphql`, `search`) from
  `x-ratelimit-limit`, `-remaining`, `-reset` and `-resource`.
- **Monitoring** (runner textfile): `agent_runner_github_requests_total{type,endpoint,outcome}`,
  `agent_runner_github_session_requests_total{session}`, and per `account` (`account:<GitHub account ID>`) and
  `resource` `agent_runner_github_rate_limit`, `agent_runner_github_rate_remaining`,
  `agent_runner_github_rate_reset_timestamp_seconds`.

### 2. Ask GitHub once

- **Objects named by their SHA** (`git/blobs`, `git/trees`, `git/commits`, `commits/<sha>`) never change: their answer
  is kept and given again without a request.
- **Everything else** with an `ETag` is asked again with `If-None-Match`; GitHub answers an unchanged resource with
  `304` and does not count it.
  The keeper's polling, the repository and ref reads of every pre-check cost nothing while
  nothing changed.
- The kept answers are keyed by a digest of the token (never the token) and the URL, so an answer is only ever given to
  the token GitHub gave it to; at most 256 MiB, least recently used out first; every use gets its own parsed copy.
  Since ADR-809 every installation token of one GitHub App, installation, repository and permission set shares one key.
- **Archives** (`github.archives`): a commit's tarball is downloaded once per token (since ADR-809: per key of the
  kept answers), repository and commit, rewritten
  as before (`tarsafe`) and kept in `<runner home>/github-archives` (at most 8 GiB, least recently used out first);
  `github.checkout`, `github.merge_base` and the keeper link it into their scratch directory.
  One download per key at a
  time; the others wait for it.
- **Contents of a merge** (`merge_base.fill`): up to 20 missing contents are read one by one, more come from the
  base's kept archive (every merge into the same base tip shares it), then from the head's.
- **Not taken**: `git` over HTTPS for checkouts and merges.
  It does not count against the REST quota, but the runner
  keeps working without the `git` binary and without running anything of a repository (ADR-015, ADR-084, ADR-352), and
  with kept archives a commit costs one request once.
  To be looked at again if the meter shows tarballs on top.
- **GraphQL** for many single reads at once: not needed while the keeper's polling is answered with `304`; to be looked
  at with the meter's figures.

### 3. One gate per account

The rate gate belongs to the GitHub account (`ops.quota_owner`: the account ID the identity check of ADR-078 §4
confirmed), per resource: every record of one account - a person's own and a company record of the same login - shares
it, and a used-up `graphql` no longer stops `core`.
A company record that holds a GitHub App (ADR-681) has no login of
its own to share: its installation tokens use the gate of their installation (`installation:<id>`) and its JWT
requests the gate `app:<app_id>`.

### 4. At the end of the quota: wait, do not fail

- **Pre-checks**: the client writes into the running step's note how long the quota stays used up whenever it or
  GitHub refuses a request for the rate limit (`quota.NOTE`).
  A check that fails while that is so is held like the
  holds of ADR-066 with the reason `github_quota` (runner migration `0050_operation_quota`), whatever the code of the
  failure; it asks GitHub again only once the reset has passed and then goes on by itself.
  Nobody is asked to do
  anything, so there is no `waiting` event and no limit of held operations per session; after two hours (two of
  GitHub's windows) it is rejected with a sentence that names the quota.
- **Executors**: a retryable failure while the quota is used up waits for the reset and runs again, without counting as
  an attempt, for at most two hours together.
- **Steps people wait for come first**: the branch keeper does nothing for a pull request while the account's `core`
  budget is below 20 % (`skipped reason=quota_low`); a conflict it already reported costs one ref read per round,
  answered with `304`.
  A GitHub refusal in a keeper round is logged with its kind (`reason=rate_limited`).
- A tarball refused for the primary limit is `rate_limited` now, not `forbidden`.

### 5. File work off the event loop

The scratch directories of `github.checkout`, `github.merge_base` and the keeper are made and removed in the `bulkio`
pool, the archive is written through a `bulkio.FileSink`, single contents are stored in the pool (the stalls
`write <- github/client.py download`, `shutil.py rmtree <- github/snapshot.py`, `pathlib.py write_bytes <-
github/merge_base.py`).

### 6. Other accounts (proposal; the App part decided by ADR-681)

Not built; for a decision of the owner, together with the task "Welches GitHub-Konto Commits und PRs macht" (company
account with the person as co-author):

- **Installation tokens of the platform's GitHub App for reads.**
  Each installation has a quota of its own (5 000 per
  hour, more for organisations with many repositories and users), independent of any person's. Checkouts, trees,
  contents, pull-request reads and the keeper's polling would use the installation of the repository's organisation;
  commits, pushes, pull requests and comments stay with the identity of ADR-078 (the person's account, or the company
  account with the person as co-author), so who acts at GitHub does not change.
  Needs: the App's private key on the
  runner devices (a secret of the operator, like the subscriptions), read permissions (`contents`, `pull_requests`,
  `metadata`) and the App installed on every organisation whose repositories tasks work on.
  Recommended: it separates
  the background reads from the account people act with.
- **Each person's own account.**
  Already the rule of ADR-070/ADR-078 for writes; it spreads the quota only when people
  connect their own GitHub accounts.
  On 2026-12-01 the person's record and both organisation records named the same
  login, so nothing would have been spread.
  A company account for writes (the other task) concentrates writes on one
  account again: with this change its gate is shared and measured, and the reads should not go through it.

> **Decided by [ADR-681](681-github-app-company-identity.md) (2026-12-05):** the App part of this proposal is decided
> differently: not one platform App for reads, but each team organization's own GitHub App as its company account, for
> **every** `github.*` type (reads, branch, commit, push, pull request, comments, reviews) in the workgroups where an
> admin enabled it and made it the default.
> Its private key is a company record of the organization (sealed for the
> organization's devices, not an operator secret); the runner mints installation tokens narrowed to the repository and
> the permissions of each operation, and every client of the record keeps the rate gate of its installation
> (`installation:<id>`, section 3).
> A private organization keeps the person's own account (ADR-113 section 1).
> The
> part "each person's own account" stays as written.
> Since [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md)
> that own account is the task owner's, where the owner released it to the workgroup.
>
> **Amended by [ADR-628](628-github-identity-of-the-task-owner.md) (2026-12-04):** "each person's own account" means
> the task owner's own account for the owner's tasks; another person who gives an instruction in that task never acts
> with their own account there.

## Consequences

- A commit read before costs nothing; a pull request whose base did not move costs the keeper nothing; a checkout of
  `develop` by a new session costs nothing while `develop` did not move (counted 0 in the test).
- At the end of the quota no step fails and no task stops: pre-checks wait held, executors wait running, and both go on
  at the reset by themselves; the keeper leaves the last 20 % to the steps people wait for.
- The figures of point 1 per endpoint, type of work and session come from the monitoring once this runs on the
  devices; the table above is what the code does.
- Next stage: the alarm below 20 % and its entry in the operations overview, and the accounts of section 6 once the
  owner decided.

## Addendum (2026-12-02, stage 2)

- **Alarm** (point 5): the Grafana rule `agent-runner-github-quota-low` (warning, no `for`) fires while
  `agent_runner_github_rate_remaining / agent_runner_github_rate_limit` of an account and resource is below 0.2 while
  its window has not ended (`agent_runner_github_rate_reset_timestamp_seconds` ahead: the gauges change only with the
  next answer of GitHub, and a passed reset means the quota is full again, as for `quota.Budget.low`) - the same
  reserve below which the branch keeper waits (section 4).
- **Operations overview** (point 5): the dashboard "Agent platform: devices" shows two panels per device, "GitHub
  quota" (the share left per account and resource, minimum in the legend) and "GitHub requests by type of work (15
  min)" (counted requests per type of work and endpoint), so a low quota names who used it.
- **Event loop** (point 6): the pre-check and the executor of `github.commit` make, trim and remove their scratch
  directory, plan the tree, scan and read the stored blobs in the `bulkio` pool, like `github.checkout` and
  `github.merge_base` since stage 1 (the stall `shutil.py rmtree <- github/snapshot.py`).
  The pool grows with the load
  (review of HOT-43): no step waits for a thread.
- **Still open**: the accounts of section 6 wait for the owner's decision.
  `git` over HTTPS and GraphQL batching
  (section 2) stay not taken until the meter of section 1 shows that tarballs or many single reads still use the quota.

## Addendum (2026-12-02, stage 3: what operations saw after release 43)

Release 43 held the work as section 4 says (39 operations held for the quota, the keeper skipped 165 rounds, the holds
ended after the reset at 00:34:37 UTC).
Three things were missing:

- **The agent did not see why.**
  A held operation's MCP call ended with a bare `pending` after 20 s and `get_operation`
  said the same, without reason or time; several agents ended their work and reported GitHub as broken.
  Now a `pending`
  answer of an operation that waits for GitHub carries `waiting {reason, until, message}` (`github_quota` or
  `github_unavailable`, the time the platform goes on, the platform's own sentence "Waiting for GitHub quota … continues
  this operation by itself at HH:MM:SS UTC.
  GitHub is not broken …").
  A guest with the change `HOT-52-waiting` gets this answer at
  once when the hold starts, not after 20 s; the end then comes with `operation.finished` as for any late result.
  This
  covers both waits: a held pre-check and an executor waiting for the reset.
  The harness rules say what such an answer
  means.
- **The overview did not show it.**
  The runner reports the earliest end of a session's GitHub quota waits to the hub
  (item `session_wait` with `cause: github_quota`, only to a hub with `model_fallback.api` 3; hub migration
  `0074_github_wait`); the task's attention record is then `working/github_wait` with `wait_until`, and the web client
  says "Wartet auf GitHub-Kontingent – weiter um {time}" / "Waiting for GitHub quota – continues at {time}".
  It counts as
  "In progress": the platform goes on by itself, nobody is asked.
- **The burst after the reset.**
  At the reset every held operation checks again at the same moment (reset + 2 s), and
  the keeper starts its rounds at that moment too.
  A pre-check is not retried, so any GitHub failure of that moment
  (unreachable, a server error) rejected the operation with `upstream_error`.
  Now a pre-check that failed with
  `upstream_error` after a request found GitHub unreachable or failing (`quota.Note.transient`) is held with the reason
  `github_unavailable` (runner migration `0066_operation_github_wait`) and checked again after 30 s; nobody is asked and
  no fixed number limits how many wait.
  The keeper does nothing while any operation waits for GitHub
  (`skipped reason=github_waiting`), so after the reset the steps of persons ask first.
  A secondary rate limit in the
  burst was already held for the quota (section 4).
- **File work off the event loop, everywhere in `github`**: the stall `unlink <- github/snapshot.py trim <-
  github/commit.py check` of release 43 is gone since stage 2 (trim in the pool).
  A check of every `async` function of
  the package moved the remaining file work into workers as well - the export's removal after a snapshot, opening and
  measuring the import archive (checkout, keeper), reading merged blobs before their upload (keeper, merge base), the
  needed-blob walk of a merge and reading the operator's token file - and a test now names any file call left in an
  `async` function of the package.

## Addendum (2026-12-02, stage 3b: what operations saw during the night of release 43/44)

- **The queue of heavy operations** (`github.heavy`, three at a time) held 76 steps between 01:30 and 02:40 (median
  257 s, longest 731 s); a `github.commit` waited for a slot to export the workspace, so commits stood `pending` for
  minutes and merge preparations ran past their ten minutes.
  The review of HOT-43 (#389) removes the slots - also the
  one `github.bundle` (HOT-58) took meanwhile - and runs the whole-repository work in the `bulkio` pool, which adds a
  thread whenever none is idle; no fixed number decides when a step runs.
  That night the runner also ran throttled and
  its loop stalled on disk access, both fixed since (release 44); since no limit is set any more, there is nothing to
  measure a limit for: what to watch is `runner.loop stalled` and the duration of `github.checkout` and
  `github.merge_base`.
- **A merge commit refused although the decision was given** (`merge_commit.unresolved`, #389): every decision for a
  path the merge did not change was refused, also `edited` for a file the session changed after `github.merge_base`,
  while the message asked for exactly that decision.
  Such a decision is now checked against the tree like any other,
  and the message says which choice matches and that a path the merge did not change needs none.
- **"Too many reads of this session run at once"**: a session may run four reads at a time, and a `get_operation` or
  `get_subagent_result` with `wait_seconds` held a place for up to 30 s, so an agent following its pending operations
  was refused.
  Reads that wait no longer count against the four (`subagents.controller.WAITING_TOOLS`).
- **"A pre-check of the operation failed."** without more: a pre-check that fails with anything but its own refusal now
  answers what failed - GitHub's answer by kind and HTTP status, or the platform's error class - and the log line
  carries the same (`precheck_failed ... kind= status=`).
  GitHub failures of the moment are held since stage 3.
  The
  eleven minutes in `received` of that night fit the commit's pre-check waiting for a slot of the queue above (its
  workspace export ran inside `heavy.slot(..., "commit_export")` with the guest connection already open); which error
  ended it only the runner's `precheck_failed` line of that time names - the answer did not.

## Addendum (2026-12-26: every Git object is asked for once)

On 2026-12-26 the installation's 7850 requests of one hour were used up at 19:40 UTC, and 4886 reads were held until 20:00.
`github.merge_base` took 1352 counted requests for 106 operations (12.8 each), 744 of them `GET /git/blobs/{sha}`, and `github.bundle` 233 for `GET /commits/{ref}`.

Two causes, both in how section 2 was built:

- **One bound for two kinds of answers.**
  The recursive listing of a repository of 38 768 entries is 9.97 MB as GitHub sends it, and every commit and every merge keeps new ones (#2452).
  About 25 of them fill 256 MiB, so they drove out blobs, comparisons and the answers with an `ETag`, and all of these were counted again.
- **One counted request per missing content.**
  Up to 20 missing contents were read one by one.

Decided:

1. **Two bounds** (`quota.ResponseCache`): the objects named by their SHA have 256 MiB of their own (`OBJECT_BYTES`), the answers with an `ETag` keep theirs (`CACHE_BYTES`), and neither drives out the other.
2. **Objects are kept compressed** (`quota.pack`) and without GitHub's headers: the listing above takes 1.55 MB instead of 9.97 MB, so the same bound holds about six times as many.
3. **Missing contents come with one Git fetch** (`objects.fetch`): `git-upload-pack`, protocol version 2, one `want` per blob, as `github.bundle` fetches its pack.
   GitHub does not count Git traffic against the REST quota.
   Each content is checked against its SHA; what the fetch does not bring is read as before, from an archive or over REST.
4. **A commit is resolved once** (`objects.commit_sha`): a full SHA that GitHub named as a commit of the repository in an earlier answer needs no `GET /commits/{ref}`.
   The daemon remembers up to 100 000 of them by repository.
   A name gives no access: the operation has read the repository with its own identity before and reads the content with it afterwards.
5. **The workflow files of a pushed commit come from its kept listing** (`push._workflow_files`): the check whether an App's push needs `workflows: write` (ADR-681 section 2) read that directory once per push, 174 counted requests in that hour.
6. **A push compares only commits the daemon did not make** (`push._made`): GitHub's answer to the creation of a commit names its parents and its verification, and the daemon keeps that answer (`commit.keep_made`).
   When they lead from the pushed commit back to the branch's tip, the push is a fast-forward, and the kept listings of both ends tell whether a workflow file changed.
   Each push sent one counted `GET /compare/{tip}...{sha}` for that, 173 in that hour.
   GitHub still refuses a move that is no fast-forward itself (`force: false`).
7. **In memory only.**
   The kept objects live in the daemon, across operations and sessions, and end with it.
   A runner device keeps nothing of an ended VM ([E-96](../KONZEPT.md#e-96)), which is why the archives on its disk left with #2797; a store on disk belongs to the central executor.

Rows R-078, R-079, R-080, R-081, R-090 and R-104 of the [request inventory](../github-request-inventory/runner-operations.md) changed (note 23 there).

## Addendum (2026-12-26: Git data travels over the Git protocol)

In the hour from 20:00 UTC of that day, 2402 of the 4277 counted requests of the first 17 minutes moved Git data: commits, trees, blobs, archives, comparisons and refs.
GitHub counts such a request over its REST API; it does not count the requests of Git's own smart HTTP protocol.
The owner's target is a tenth of the requests ("Wir müssen 90% einsparen, wir brauchen mindestens Faktor 10.").

This decision (#3055) replaces "`git` over HTTPS [...] stay not taken" of stage 2 and the judgement of [ADR-798](798-github-limit-never-holds-up-work.md) on it; the `git` binary is still not used.
ADR-798 found the gain small, because a commit of text files costs two writes; the meter shows now that the reads before and after those writes are the larger part.

Decided:

1. **Every transfer of Git data uses smart HTTP**: `git-upload-pack` of protocol version 2 to read, `git-receive-pack` to write (`gitdata`, `gitsend`, `objects`, `archives`).
2. **What a fetch told is not asked again.**
   The commits, their trees, parents and times stay in the daemon's memory by repository (`quota.ResponseCache.graph`), the listings of trees with the kept objects.
   Merge bases, ancestry, fast-forwards and changed workflow files are computed from them (`gitdata.merge_base`, `gitdata.contains`, `push._changed`).
   A question is never answered from a history that is cut where the missing part could change the answer.
3. **Every object is checked**: it is read under the ID its content has, so nothing is taken for the object asked for but itself.
4. **A commit keeps one request**, `POST /repos/{r}/git/commits`.
   GitHub signs the commit of an App only there ([ADR-681](681-github-app-company-identity.md) section 4), and there it takes the SSH signature of a person's or company's key.
   A commit pushed over Git would carry a person's signature as well, but an App has no key of its own whose signature GitHub calls verified.
5. **Its content comes before it with one push of a temporary ref** (`gitsend.held`), `refs/agent/transfer/<UUIDv7>`.
   No branch or tag rule, pull request or workflow can mean a ref outside `refs/heads/` and `refs/tags/`.
   The ref is deleted when the request is done, also when it failed.
   One a daemon left behind is deleted with a later one, once this daemon has seen it for an hour by its own clock (`gitsend.STALE_S`).
   A daemon relies on its own ref for half an hour at most (`gitsend.HELD_S`) and goes on over REST after that, so no runner deletes a transfer that is still in use.
6. **A branch is created and moved with a push of the ref alone** (`gitsend.move`), from exactly the commit the operation saw.
   GitHub compares that commit as it moves the branch, so a branch that moved meanwhile is refused and never overwritten.
   The way back of `github.rebase` names that commit as well: the GraphQL mutation `updateRefs` with `beforeOid` (`rebase.MOVE`).
   The forced update of REST names no commit it expects, so nothing sends it.
   The way back of `github.push` is the REST update without force, which GitHub takes only as a fast-forward.
   The rules of the repository for a branch hold for a push as for the REST request, and the operation's own checks before it do not change.
7. **The way over REST stays as the way back.**
   When the Git protocol does not answer, for whatever reason, the operation sends the requests of before, whose answers and refusals the session sees.
   Its short questions wait 30 s for an answer, as a REST request does, so a Git host that hangs does not hold up the way back.
   So nothing here depends on a behaviour GitHub does not document.
8. **The token** goes as HTTP Basic credential to the configured web host only, without a redirect; it is in no message and no log line and reaches no VM.

Whole commits are read from the Git mirror of the local network first where the hub gives a ticket, and from GitHub as described here otherwise ([ADR-4717](4717-a-git-mirror-in-the-local-network-serves-reads.md)).

### Counted requests per operation

The figures are asserted by `tests/platform/runner/github/test_git_bounds.py`, each operation in a daemon that keeps nothing yet; "before" is the way over REST with the same work.
The read of the repository itself (`GET /repos/{r}`, kept for minutes for all operations) is not in them.

| Operation | Work of the test | Before | After | What remains |
|---|---|---|---|---|
| `github.checkout` | a branch | 2 | 0 | - |
| `github.merge_base` | six files changed on both sides | 19 | 1 | the pull request, no Git data |
| `github.commit` | one text, one binary file | 5 | 1 | `POST git/commits` |
| `github.push` | a new branch | 3 | 0 | - |
| `github.create_branch` | from a branch | 2 | 0 | - |
| `github.bundle` | two branches | 2 | 0 | - |
| `github.rebase` | three commits, three merged files | 26 | 3 | `POST git/commits` per commit |
| all | | 59 | 5 | a factor of 11.8; Git data alone 58 to 4, 14.5 |

Since the ADR-695 addendum of 2026-12-29 the push's "before" holds a third request: without the Git protocol the boundary walk of the merge owner's head proof compares the default branch with the head (`push._compare`, `GET /repos/{r}/compare/{default}...{sha}`, R-140 of the runner's inventory); with it the walk is free.

Applied to the measured 17 minutes, the 2402 requests of these operations become the 136 `POST git/commits`, a factor of 17.7.
That is an estimate from the measurement and the bounds above, not a measurement; the meter names the new figure after the release.

The whole traffic of the installation does not reach a factor of 10 with this alone.
Git data was 56 % of it; the rest are the states of pull requests, checks and logs, which ADR-2032 takes from the hub's mirror (#3054).

### What stays over REST, and why

- `POST git/commits`, one per commit: point 4.
- `GET compare` or `GET commits/{sha}`, one per push: only for commits this daemon did not make, since only GitHub knows whether it calls a signature valid.
- `GET commits/{short SHA}`: the Git protocol cannot complete a short SHA.
- `GET compare` of `github.workflow_dispatch`: its rules read the changed files with their former names as GitHub names them (ADR-1259).
- `POST forks` and `POST merge-upstream`: no Git data.

### What GitHub documents and what it does not

- Documented: `updateRefs` moves a ref only when it points at `beforeOid`, and refuses otherwise.
- Documented: a commit an App makes over REST without an author, a committer or a signature is signed by GitHub; protocol version 2 and its filters.
- Observed, not documented: GitHub does not count Git traffic against the REST quota.
- Not documented: refs outside `refs/heads/` and `refs/tags/`, and that `POST git/commits` sees a tree that came with a push.
  Point 7 covers both.
- GitHub recommends at most six pushes a minute per repository, and names no refusal beyond it.
  A commit costs two pushes, the content and the deletion of its ref, and a move of a branch one.
  In a busy hour that is more than recommended; moving the branches over REST instead would halve the saving of commits and pushes (a factor of 8.8 on the measured operations).
  A refused push falls back to REST and is counted there.

### Amendment (#3066): files by path, and the findings of the review

- **Files and directories by path** come over the Git protocol too (`gitfiles.contents`): the rule of the pull request text, the override of the approval rule, the CI definition, the migration series, a workflow file.
  The commit names its tree, and each tree on the way is one object fetched by its SHA, so a directory that did not change is never fetched again.
- **Whether a new pull request changes only Markdown files** is told by the trees of the branch and of its merge base (`gitfiles.changed`), read only where they differ.
- **The files of an organization skill set** come with one fetch instead of one request each (`skills.fetch`, ADR-433).
- Counted by `tests/platform/runner/github/test_gitfiles_bounds.py`, each in a daemon that keeps nothing yet:

| Read | Before | After |
|---|---|---|
| The rule of the pull request text, file at the root | 2 | 0 |
| Whether a new pull request is Markdown-only | 1 | 0 |
| The CI definition of a base | 1 | 0 |
| The migration series of a base with their files | 3 | 0 |
| The override of the approval rule | 1 | 0 |

- **Questions to the commit graph work on a copy.**
  Two operations share the graph of a repository, and a commit that arrived while a question was read could hide that the history was cut there; the merge base could then be wrong.
- **Bounds against small repositories that unfold to large ones**: all paths of a listing together (`gitdata.LISTING_PATHS`), the entries a comparison visits (`gitfiles.ENTRIES_MAX`), the content of one push (`gitsend.CONTENT_LIMIT`).
  What is beyond them goes over REST.
- **The temporary ref** is deleted also when the operation is cancelled, and its deletion holds up a finished commit for 20 s at most.
- **A refusal by a rule of a branch** reaches the session as GitHub's refusal; before, it was reported as a branch that had moved.

Not moved, with the reason:

- `GET compare` of `github.workflow_dispatch` and of the CI controller's release rule, and the reads of commits by the review check of `github.comment`: few, and kept by their SHAs or by `ETag`.
- The archive link of a CI check on another device: only GitHub can give a link that carries no token.
- The reads of central builds: another App with a quota of its own.
- `GET git/trees` of a skill set: its rules need the size of every file, which the Git protocol does not name.
- **An empty directory of a commit stays.**
  A tree may hold an entry of an empty directory, which no workspace shows and `git` itself never writes.
  A commit and a rebase keep these entries (`gitobj.Leaves`), and a merge treats them like files: kept by both sides or added by one.
- **A pack has a bound for its objects** (`gitwire.OBJECTS_MAX`) **and for the width of its numbers** (`gitwire.NUMBER_BITS`), beside the bound of its bytes.
  Empty objects cost no byte of the limit, and a number without an end would be read ever slower.

### Consequences

- A file with the attribute `export-ignore` is in a checkout now, as in a clone; GitHub's archive leaves it out.
- Nothing is written to a device beyond the scratch directory of the operation (E-96), and what is kept goes with the daemon.

Note 24 of the [request inventory](../github-request-inventory/runner-operations.md) names the rows this changes.
