# ADR-1137: The hub itself keeps the complete, current pull request state of the core repositories

Status: Proposed (2026-12-14)
Amended by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (2026-12-15, rule E-88): the reader stays read-only; the hub's state of the pull requests becomes the source of every coordination (work packages P2, P3, P5, P8), and the hub's second App that only it holds writes merges,
decision D-1 of ADR-1316 as the owner took it on 2026-12-18 ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md)); open for checks, statuses and actions (P10, P11a).
The hub keeps every linked pull request of every repository its Apps are installed on (D-2).
Since 2026-12-22 (contracts/changes/PR-LINK-PULLS.md) that holds for the end of a linked pull request: the hub keeps
the pull request of every link a device or a member names in the clear (`hub.pr_link_pull`) and reads whether one of a
closed task's links ended with the installation of section 2, bound to every repository it reaches
(`agent_hub.pulls.linked`); that read is no reconciliation of the repository and adds nothing to its other sections.
Amended on 2026-12-19 by the owner's decision that every GitHub function of the Agent runs under the one existing App "DFX Agent" (6080269) ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md)): the read-only reader App of section 2 is replaced by "DFX Agent" in the single-App work, without reusing the reader's key, and runs as it is until then.
That single-App work is [ADR-1759](1759-one-github-app-for-dfx-agent.md): the reader moves to the role `reader` of the hub's one App once its parity is verified, and keeps its separate read-only App only until then.
Amended by the addendum of 2026-12-21 of [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md): `review2` and `merge_ready` count only a Review 2 of the model the approval policy requires for the base (section 5).
Since ADR-1316 P3 (2026-12-21, pull request #1968) the conflict watch takes the state of a core repository's linked pull request from this reader.
The watching device names the link's pull request in the clear (as section 6's involvement rows do), and the hub keeps that join on the link's watch row (`hub.pr_link_watch.repo_id`, `number`).
The hub serves its own state of the link from this reader only while `hub.core_pull_task` ties the pull request to the link's watching task.
Amended by [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) (2026-12-17): the reader also reads the repositories of the core organization's overview setting that `core_repos.json` does not list, with `coordinated` false, and only coordinated repositories take part in A38 coordination and in the summary of section 7.
Amended by [ADR-2784](2784-the-hub-reads-the-lists-of-test-runs-and-response-times.md) (2026-12-26): the reader also keeps the lists of test runs and response times of the core repositories (sections 3 and 4).
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the state of a repository's pull requests is readable by the members of a workgroup the repository is assigned to and by admins, no longer by every member of the organization (sections 7 and 8); the reader itself reads on as before, with tokens narrowed to the repository it reads (package RA-11).
Amended by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md) (2026-12-30): the hub's list names no heavy suites, and no check is marked as one (sections 1, 4 and 8).

- [KONZEPT](../KONZEPT.md): [E-83](../KONZEPT.md#e-83), [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78)
- Deviates from DESIGN.md: no (the legacy design's hub reads GitHub itself; the platform rules this changes are listed under "Rules this decision changes")
- Summary: The hub reads the pull requests of every core repository of `docs/a38.md` itself, with a read-only GitHub App of its own, on GitHub's webhook deliveries and in a reconciliation every 60 seconds.
  It keeps the current state of every pull request in the clear in its own tables, with every change append-only, and answers counts, conflicts, the ones ready to merge (`merge_ready`) and the full list in one indexed query (p95 below 100 ms at the hub).
  That bound at the 95th percentile is open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).
  No runner, executor or other device reads GitHub for it.

(Numbered after its pull request, `adr/README.md`.)

Amends:

- [ADR-1035](1035-central-repository-overview.md): retires sections 1 to 5, 9 and 10 of ADR-1035; replaces parts of sections 6 to 8 as section 9 lists
- [ADR-538](538-a-runner-is-only-hardware.md): one credential function on the hub
- [ADR-798](798-github-limit-never-holds-up-work.md) addendum 1: the hub uses the deliveries of the core repositories itself
- [ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) and [ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md): a clear task link for core repositories

## Context

### The owner's decision (2026-12-14, verbatim except for one elision: `[…]` stands for an internal name the name scan refuses)

> Ich will, dass Agent vollständig Bescheid weiß über alle Pull-Requests der Repos, welche Agent aktiv monitort.
> Alle Repos, die wir als Core-DFX-Repos deklariert haben, müssen zwingend fortlaufend aktiv gemonitort werden von Agent.
> Alles läuft zentral auf dem Agent Hub, kein anderes Gerät.
> Wenn sich an einem […] Core Repo etwas ändert, ein Pull Request eröffnet wird, ein Pull Request geschlossen wird, ein neuer Kommentar gepostet wird, ein neuer Commit gepostet wird, egal was, muss Agent das zentral wissen.
> In einer zentralen Datenbank müssen diese Pull Requests alle dokumentiert sein mit dem aktuellen Zustand.
> Nicht ein veralteter Zustand, immer der aktuellste Zustand.
> Und wenn ich frage, wie viele offene Pull Requests haben wir?
> Haben die Pull Requests Merge Conflicts?
> Ja oder nein?
> Dann müssen alle diese Informationen innerhalb 100 Millisekunden von Agent Hub kommen.
> All diese Informationen müssen vollständig gesynkt in der Hub-Datenbank liegen.

The owner's order passed on with it: the pull request state of the core repositories is a function of the hub itself; no central executor and no runner device reads GitHub for it.

### Why ADR-1035 as built never worked

ADR-1035 gave the read to the central executor of ADR-538: a platform device with a central certificate that the hub assigns the watched repositories to.
`hub.central_certificate` has no row in production, staging or development, so no device was ever the reader of an entry, and the overview never received a report.
The design also needed the workgroup keys on that device to seal names, titles and tags, and the hub could not join a pull request to its task without them.

### What the hub already has

- `POST /v1/github/webhooks` verifies GitHub's deliveries for the hooks of `hub.github_hook` (ADR-798 addendum 1) and keeps their routed fields; today only the platform devices read them as a feed.
- The hub runs periodic jobs in its own process (`agent_hub/jobs/runner.py`) and already holds one read credential of its own, the login at the log store (`AGENT_HUB_LOKI_*`, ADR-775), from its service environment.
- `hub.row_history` keeps every overwritten row through the trigger `hub.keep_row()` (E-66).

## Decision

### 1. The scope: the core repositories of `docs/a38.md`, automatically

- The hub's list is the versioned file `src/agent_hub/pulls/core_repos.json`: one entry per repository of the section "Core repositories" of `docs/a38.md`, with its branches (`develop`, `staging`, `main` as the row names them).
- A test (`tests/platform/hub/pulls/test_core_repos_doc.py`) parses that section and fails when the file and the document differ in a repository or a branch, so a repository added to or removed from the document is added to or removed from the file in the same pull request.
- The document names two repositories without their names (the private API repository, the organization's internal repository); the file names them by an alias (`api`, `internal`), and the hub's environment maps each alias to its `owner/name` (`AGENT_HUB_CORE_REPO_ALIASES`, for example `api=DFXswiss/<name>`), so no private name enters this public repository.
- At start and every 10 minutes the hub writes the file's list into `hub.core_repo`: a new repository gets a row (`listed_at`), a repository no longer in the file gets `unlisted_at` and is no longer read, and its rows stay (E-66).
- An alias without a mapping, or a repository the App cannot read, is kept with its error (`read_error`: `alias_unmapped`, `not_installed`, `forbidden`) and shown in every answer; it is never skipped silently.
  Amended by [ADR-2869](2869-a-core-repository-of-a-second-organization-counts-once-the-app-reaches-it.md) (2026-12-26): an entry with `when: reached` is no core repository while the App does not reach it, so it has no listed row and no error until then.
- The repositories belong to the organization the environment names (`AGENT_HUB_CORE_REPOS_ORG`, the DFX organization's ID in each environment); there is no manual watch, and the routes `repo-watches` of ADR-1035 are retired.

Amended on 2027-01-01 (pull request #5380): **a repository is its GitHub ID, and its name follows GitHub.**

- GitHub's `repository` delivery of the action `renamed` moves the listed row and every setting, grant, request and link of the repository to the new name in the pass it wakes (`agent_hub.pulls.renames`).
- The job `pulls.covered_repos` compares the names of each ID with the list of the installations every minute, as a safety net only, and logs a rename it finds as a defect of the event path; it also repairs the renames from before this amendment.
- `hub.repo_former_name` keeps every former name with the ID, so a question by the old name, and a versioned list written before the rename, mean the renamed repository.
- Once another repository has the old name, that name means the other repository alone from that time on, and no rule or link of the renamed one holds for it.
- A name of a versioned list or of a constant in the code means the repository that had the name first, and every rule, right and layout given by such a name follows that repository (`agent_hub.repo_names`): the release approval (ADR-1821), the layout of the feature switches (ADR-1276), the light checks and the lists.
- One rule keeps the pinned name: the visual baseline carry (ADR-1525) is the guard's text copied unchanged (`agent_hub.automerge.rules.visual_copy`), so it names its adopter by the name in that text and carries nothing for a renamed adopter until a reviewed change of the text names the new one.
- GitHub's kept answer on the reach of an installation follows a rename with both of its lists, the repositories it reaches and those of them it may only read.
- Where the hub does not know since when another repository has the old name, every merge grant, merge order and other order of that name is held: it applies to neither of the two repositories, and an admin gives each its own.
- Where a rule of the new name counts already, the one of the old name is held too, so it applies to no repository that gets the old name later.
- A held row keeps everything it says and has a name only the hub gives (`<former name>.held-<GitHub ID>-<time>.git`), because GitHub gives no repository a name that ends in `.git`.
  The hub deletes none of them.
- Each entry of a versioned list means a repository of its own by GitHub's ID, so after two repositories swapped their names each keeps the entry written for it.
- The names of a rename are the writing transaction's own until its commit, and only then those of the process.
- The comparison of the lists follows two swapped names as well: one of the two has a name of the hub's own (`<former name>.moving-<GitHub ID>-<time>.git`) until its new one is free.
- The tag of a pull request is computed by the clients from the repository's name, so `GET /v1/me` names the former names with the time each repository had them, and a client looks under each of them for that time alone (`contracts/changes/RENAMED-REPOS.md`).
- `hub.repo_former_name` has one row per time a repository had a name (`held_from`).
  Its migration `20270101213700` was changed in place, because no branch a deployment uses had it yet.
- Rows nobody changes after they were written (`hub.merge_operation`, `hub.pull_record`) keep the name of their time.

### 2. Who reads GitHub: the hub, with a read-only GitHub App of its own

- A separate GitHub App "agent hub reader", owned by the GitHub organization DFXswiss, installed on DFXswiss for the selected core repositories (or all repositories, so a new core repository needs no change at GitHub).
- Repository permissions, all read-only: Metadata, Pull requests, Contents, Checks, Commit statuses, Issues, Actions (for the workflow names of check suites); no organization or account permission, no write permission of any kind.
- The hub holds the App's ID, the installation's ID and the private key (`AGENT_HUB_GITHUB_APP_ID`, `AGENT_HUB_GITHUB_APP_INSTALLATION_ID`, `AGENT_HUB_GITHUB_APP_KEY` with the PEM in base64), in its service environment like the other hub secrets (runbook `hub-operation.md` section 1), never in a file of the repository and never in the database.
- The hub checks these variables at its start: the three App variables are set all together or not at all, and a malformed or partial set refuses the start with a message that names the variable and never the value, like an unknown `AGENT_HUB_*` name (runbook section 2).
- The hub signs an App JWT (RS256, 9 minutes) in memory and exchanges it for an installation token (one hour), which it keeps in memory only and renews 50 minutes after its issue or 5 minutes before its expiry, whichever comes first; neither the key nor a token is logged, audited, stored or answered.
- Without these variables the reader does not run; that is the only switch (no feature switch).

**The reader's state**, answered with every read of section 7:

- `ok`, with `reconcile_seconds` (60, or 300 while the bucket runs low, section 3);
- `throttled`, with `reset_at`: the bucket is spent or GitHub's secondary limit holds the reader (section 3);
- `not_configured`: the App variables are not set.

A repository the reader cannot read carries its read error instead of a new state: `not_installed` (GraphQL `NOT_FOUND` on the repository's path: the App is not installed on it), `forbidden` (GraphQL `FORBIDDEN` on that path) or `alias_unmapped` (section 1); its last read state stays with its `read_at`.
- One App installation is one rate limit bucket, so only one hub reads with it: production.
  Staging and development run the reader only with an App of their own, or not at all.
- The App's key is a credential on the hub: the hub can read the code of every repository the App is installed on.
  It cannot write anything at GitHub.

### 3. Freshness: webhooks first, the hub's own reconciliation as the bound

**Webhooks.**
The App's webhook goes to `https://<hub>/v1/github/webhooks` (content type JSON) with the secret of a hook the platform operator creates for the owner `dfxswiss` (`POST /v1/platform/github-hooks`).
It delivers for the installed repositories the events `pull_request` (every action), `pull_request_review`, `pull_request_review_comment`, `issue_comment`, `check_run`, `check_suite`, `status`, `push` and `issues`.
`pull_request_review_comment` is added to `deliveries.EVENTS`.
A second hook of the same owner is a rotation (ADR-798 A1.2): the older secret stays valid for one more day, then ends.
Within that day every webhook of the owner DFXswiss that is signed with the older secret gets the new one in GitHub's form, or is removed there:

- the organization webhook of ADR-798 A1.7 step 2 (DFXswiss → Settings → Webhooks), where it still exists;
- the webhook of the DFX GitHub App of ADR-681 (the App's settings → Webhook), where ADR-798 A1.7 step 4 moved the deliveries to it;
- at a later rotation, also the webhook of this reader App.

A webhook still signed with the ended secret is refused (`401 signature_invalid`, counted per reason) and its deliveries are lost until it gets the new secret; the reconciliation bounds the loss to 60 seconds for the core repositories.
A delivery of any of these webhooks is used, and two deliveries of one change cost one read (coalescing below).
The runbook `hub-operation.md` section 2.1 names the steps of a rotation.

After it verified a delivery, `post_delivery` hands the routed fields of a delivery of a listed repository to the hub's pull reader in memory (in process, no device); the stored delivery stays sealed for the platform key as ADR-798 A1.3a says.
What the reader writes in the clear lies only in the tables of section 4.

- `pull_request`: the payload's own fields (number, title, author, draft, state, base, head branch and SHA, merged, merged by, times) are written at once when the payload's `updated_at` is not older than the stored one.
  Then the pull request is read (below) for the fields the payload lacks.
- `issue_comment` of a pull request, `pull_request_review`, `pull_request_review_comment`: the pull request is read, with its comments newer than the newest stored one.
- `check_run`, `status`: written straight from the payload into `hub.core_check` (head SHA, name, status, conclusion, times), without a call to GitHub; the hub then recomputes the CI rollup of every pull request and listed branch whose head is that commit (an index on `head_sha`).
- `check_suite`: its state is written the same way; on the action `completed` the pull requests with that head are read (the rollup's confirmation and the merge state).
- A check event other than a completed check suite reads a pull request only when the rollup the hub recomputed changed (for example the first failure), and at most once per 30 seconds per pull request.
- `push` to a listed branch: the branch's head and CI are read, and every open pull request into that branch gets `mergeable_current` false (its last known `mergeable` and `mergeable_for` stay) and is read in batches (GitHub computes the merge state again after a move of the base).
  Since #4601 the open pull requests into a branch the hub does not list are marked and read likewise, and so are those into a listed branch the reconciliation finds at another head than the kept one.
  Since #4721 an answer on the merge state the base moved under is not written as current but read again ([ADR-3826](3826-the-hub-judges-the-database-change-notice.md), third amendment).
- `push` to another branch: the pull requests with that head branch are read.
- `issues`: the repository's count of open issues is read.

Reads are coalesced per pull request: at most one read per 3 seconds; a delivery during a read marks it dirty and it is read once more after the read.

**Reconciliation.**
Amended on 2026-12-30 by [E-105](../KONZEPT.md#e-105): the webhook deliveries have to be the way an event arrives, and the reconciliation below may only be a safety net.
The hub's job `pulls.reconcile` reads every listed repository completely every 60 seconds, the repositories spread evenly over the minute: every open pull request (100 per page) with the state fields, the head's CI rollup, the comment count and the merge state, the heads and CI of the listed branches and the count of open issues.
A pull request whose state fields differ from the stored ones is read in full; one the hub holds open but GitHub no longer lists is read by number and stored `merged` or `closed` with its time and who merged it.
So a lost delivery is corrected within 60 seconds, and without any webhook the data is at most about 65 seconds old.
Amended on 2026-12-31: [ADR-4716](4716-the-mirror-runs-in-a-process-of-its-own.md) runs the reconciliation in the job `pulls.reconcile`, apart from the job `pulls.read`, which it was a step of from 2026-12-22 on, in the mirror process or in a lane of the hub, under the same rate budget.
Amended on 2026-12-26: [ADR-2939](2939-the-facts-of-a-merge-are-built-by-the-event.md) adds the job `pulls.ready`, which builds the facts a merge waits for beside the reader, under the same rate guard.
Amended on 2026-12-22: [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) proposes that the stored delivery carries the fact, so the reads this section queues after a delivery end, except the merge state.
It also proposes that a lost delivery is found on GitHub's list of deliveries within 30 seconds of GitHub listing it and that this reconciliation becomes the anchor of its section 7.

**The merge state.**
GitHub answers `UNKNOWN` while it computes the merge state.
The hub never stores `UNKNOWN` as an answer: it keeps the last known state with the head and base SHA it was computed for, sets `mergeable_pending_since`, and reads the merge state again after 2, 4, 8, 16 and 30 seconds and then every 30 seconds until GitHub answers `MERGEABLE` or `CONFLICTING`.
An answer whose base moved while GitHub was asked is not taken and asked again at once, without a wait ([ADR-3826](3826-the-hub-judges-the-database-change-notice.md), fourth amendment).
An answer is `mergeable: "clean"` or `"conflict"` with `mergeable_for` (the head and base SHA) and `mergeable_current` (false while a newer head or base waits for GitHub); it is `null` only for a pull request GitHub never computed yet.

**Rate budget** (an installation of a GitHub App has at least 5,000 GraphQL points per hour; the secondary limit is 2,000 points per minute).

The deliveries of one push to the head of a pull request with a typical CI of 60 jobs in 5 workflows:

- `pull_request` `synchronize`: 1;
- `check_run`: `created` and `completed` per job, 60 × 2 = 120;
- `check_suite`: `requested` and `completed` per workflow, 5 × 2 = 10;
- `status`: about 4 commit statuses of other apps (for example `agent/migrations` and the guard), each `pending` then final, 4 × 2 = 8;
- together about 139 deliveries per push.

What they cost:

- If each delivery read the pull request (about 1.5 points, coalesced only per 3 seconds over a CI of about 15 minutes), one push could cost up to about 139 × 1.5 ≈ 210 points; 60 pushes an hour would be 12,600 points, more than twice the bound.
- With the decision above: the 128 `check_run` and `status` deliveries cost nothing (payload only); the `synchronize` read costs about 2 points; at most 5 reads for the completed check suites and at most 2 for a changed rollup cost about 7 × 1.5 ≈ 10.5 points; the merge state of the new head costs about 3 points with its retries.
  Together at most about 16 points per push.
- Reconciliation: one query per page of 100 open pull requests costs about 3 points; about 280 open pull requests in 8 repositories are about 10 pages per minute, 10 × 3 × 60 = 1,800 points per hour.
- Pushes: a busy hour of 60 pushes to heads costs 60 × 16 = 960 points.
- Comments and reviews: about 200 such deliveries an hour, one read each of about 1.5 points, 300 points.
- Merge state after pushes to a base: one batched query of 50 pull requests costs about 1 point; 30 pushes to bases an hour with retries cost about 300 points.
- Together 1,800 + 960 + 300 + 300 = 3,360 points per hour at a busy hour, 67 % of the bound; at 120 pushes an hour 4,320 points (86 %), where the guard below stretches the reconciliation.
- The stages of merged pull requests (the job `glance.stages` of TASK-GLANCE, `agent_hub.glance.check`) use the same installation: one pass every 150 seconds with at most 5 pull requests of at most 5 queries of about 1 point, at most 600 points per hour, so 3,960 (79 %) at a busy hour and 4,920 (98 %) at 120 pushes.
  The job runs only while the guard is `ok`: below 1,000 remaining points and while throttled it sends nothing, so it never takes the points the stretched reconciliation saves.

The guard: every query asks GitHub's `rateLimit { remaining resetAt }`.
Amended on 2026-12-27 (#3241): GitHub counts REST (`core`) and GraphQL (`graphql`) apart, and `core` as two separate budgets split by endpoint family, each with its own window ([ADR-1914](1914-every-github-quota-wait-is-a-defect.md) names the measurement).
The guard keeps every live window of both resources, from the rate headers of every answer and from `rateLimit`, and the tightest live window of each decides.
It keeps at most four windows of a resource: of more, the one with the most points left goes, but never the one below 200 points that resets last, so no pause ends early.
Resets at most 5 seconds apart are one window, because GitHub names the reset of the same window a second apart.
A threshold below holds when it holds for any live window, `reset_at` is the latest reset of those below 200 points, and a window that is over holds nothing.
Before, one reading stood for all, the one that resets last: on 2026-12-27 from 10:01 to 10:05 UTC it was the fresh `core` budget 2, while budget 1 fell from 3,551 to 2,820 of 7,850.
The App's own bucket, which the token mints spend, is kept apart and never stands for the installation's `core`.
The guard of the reader and of `pulls.ready` is fed by the answers of the hub's own installation only; every other installation, further ([ADR-2842](2842-the-hub-acts-through-further-installations-of-its-app.md)) or head read ([ADR-1778](1778-github-access-is-the-organizations-decision.md) section 9), has one of its own from its first request on.
Where one figure is shown (the record of a failed read), it is the live window with the fewest points left.

- Below 1,000 remaining points the reconciliation runs every 300 seconds instead of 60 (`ok` with `reconcile_seconds` 300), which saves 1,440 points an hour.
- Below 200 remaining points, or when GitHub answers that the bucket is spent, the reader is `throttled` with `reset_at`:
  - payload-only writes go on (`pull_request` fields, `check_run`, `check_suite` and `status` into `hub.core_check` and the recomputed rollup), because they need no call to GitHub;
  - every read is queued, once per pull request, and no query is sent until `reset_at`;
  - after the reset the reconciliation runs first, one full pass of every repository, and only then the queued reads that pass did not already settle.
    Amendment of 2026-12-22 (#2043): every pass, also the first after a reset, first builds the auto-merge facts of up to two pull requests that may be finished or that a live merge request names (`hubfacts.URGENT_PER_PASS`, ADR-695, addendum of 2026-12-15, amendment of 2026-12-22); the reconciliation then runs before the queued reads as before.
    Amendment of 2026-12-24 (#2576): the first builds of a pass are every pull request that changed since its build, up to `hubfacts.URGENT_PER_PASS` 24, four at once (`hubfacts.CONCURRENT`); while the guard is slow, one at a time and only changes.
- GitHub's secondary limit: a refusal that names a wait (`Retry-After`, or `x-ratelimit-reset` with no remaining points) holds every query for that wait; one that names none holds every query for 60 seconds.
  The reader is `throttled` with `reset_at` meanwhile, and the same rules apply.

### 4. What the hub keeps

One migration (`<timestamp>_core_pulls`, created with `scripts/new_migration.py hub core_pulls`) adds these tables; every overwritten row is copied by `hub.keep_row()` (E-66), and `src/agent_hub/storage/history.py` names each as kept.

This list is the complete set of columns; section 8 and 04-crypto.md section 7 name the same.

- `hub.core_repo`: ID, organization, `full_name` (lower case), alias, GitHub's repository ID, `private`, default branch, `listed_at`, `unlisted_at`, `read_at`, `read_error`, `open_issues`, the reader's state.
  - The reader's state with its details of section 2: `reader` (`ok`, `throttled`, `not_configured`), `reconcile_seconds` (60 or 300, exactly while `ok`) and `reader_reset_at` (exactly while `throttled`), so every answer shows what the database holds.
  - `one_review_authors`: the logins of `one_review_authors` of the repository's `.github/pr-guard.json` on its default branch, which the reader reads (section 5); NULL while it has not read them.
  - Since #2451 no derived field reads the list (section 5, "Ready to merge"), so a write of the webhook hand-off derives the same with the list and without it; the list stays a fact of the repository.
- `hub.core_branch`: per repository and listed branch its name, head SHA, its CI state and counts per conclusion, `read_at`, `listed_at` and `unlisted_at` (a branch no longer in `core_repos.json` is unlisted, never deleted, E-66).
- `hub.core_pull`: one current row per repository and number.
  - GitHub's facts: number, title (300 characters at most), author login, `draft` (`isDraft`), `labels` (their names), `state` (`open`, `merged`, `closed`), base and head branch, head SHA, `merged_by`, `created_at`, `updated_at`, `merged_at`, `closed_at`, and GitHub's `review_decision` (`reviewDecision`, stored for display only, no rule reads it).
  - The merge state of section 3: `mergeable`, `mergeable_for` (the head and base SHA), `mergeable_current`, `mergeable_pending_since`.
  - The CI of the head: `ci` (`success`, `failure`, `pending`, `none`, recomputed from `hub.core_check`, confirmed by GitHub's `statusCheckRollup`) and the counts per conclusion.
    The hub's own statuses `agent/hub` and `agent/light-checks` count in neither, and the comparison with GitHub's rollup accounts for them ([ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md)).
  - The A38 review state (section 5): `review1` and `review2`, each the count, the newest result, the head it names and `on_head`.
  - `comments`, the newest comment's ID, author and time.
  - Computed at write time: `release`, `counted`, `merge_ready` and the class (section 5); `read_at` and the delivery (its `seq`) or reconciliation that wrote it.
- `hub.core_check`: one row per check suite, check run or commit status of a head that is or was the head of a pull request or a listed branch.
  Its columns: head SHA, kind (`check_suite`, `check_run`, `status`), name (the suite's app or workflow name, the run's name, the status's context), workflow, status, conclusion, GitHub's ID, `started_at`, `completed_at`, `updated_at`, and `heavy`, which is written no more (ADR-4554).
- `hub.core_review`: one row per A38 review comment (section 5): comment ID, pull request, run, the head it names, the result and the number of defects, its author and its time.
- `hub.core_pull_change`: append-only, one row per change the hub writes (`opened`, `merged`, `closed`, `reopened`, `head`, `draft`, `mergeable`, `ci`, `review`, `class`, `comment`, `task`), with the field's old and new value, its time and the delivery or read that caused it.
- `hub.core_pull_task`: per pull request and source its task, session, operation, role, source (`operation`, `title`) and time (section 6).

Not kept, because GitHub holds them and no answer needs them (E-67): the body of a pull request, the text of comments and reviews, diffs, file contents and the logs of check runs.
The read values of the two lists of test runs and response times are the one exception, in the tables `core_list` and `core_list_row` of ADR-2784.

### 5. The review state, ready to merge and the classes

**The hub's parser of A38 review comments.**
The hub may not import `agent_cli` (00-overview.md section 5, `tests/platform/test_import_boundaries.py`), and this decision changes no import rule.
So the hub reads the review comments with a parser of its own, `agent_hub/pulls/a38_reviews.py`: a copy of `src/agent_cli/a38_review.py`, adapted and limited to what the reader needs, whose module docstring names its origin.
It answers for a comment only whether it is an A38 review comment, its run (first or second), the head it names and its defects (none, their count, or `invalid` for a record the guard would not count).
The way the rule allows has its precedent in the usage parsers of `agent_cli.usage`, copied and adapted for the platform (00-overview.md section 5).
The fixture set `tests/platform/fixtures/a38_review_comments/` holds review records of both runs with and without defects, wrong and stale heads, malformed blocks and comments that only look like a review.
So the copy cannot drift, one test (`tests/platform/hub/pulls/test_a38_review_parity.py`) runs every fixture through both the hub's parser and `agent_cli.a38_review` and requires equal results.
A change of `agent_cli.a38_review` that changes one of these answers fails that test until the copy follows; `src/agent_cli/a38_review.py` is a protected path, and nothing in it changes.

Per pull request the row holds `review1` and `review2`: the number of such comments, the result of the newest (`no_defect`, `defects`, `invalid`), the head it names and whether that is the current head (`on_head`).
Amended by the ADR-1417 addendum of 2026-12-21: where the approval policy names the model of Review 2 for the base, the newest Review 2 comment gives `review2` its result only when it is of that model or invalid, and no older one stands in for it, as the guard chooses it (`pulls.store.counted_review`, ADR-1153 decision 3).
The same holds for `merge_ready` below, and `hub.core_review` keeps every comment with its model.

**Ready to merge** (the owner's rule, point 4 of the owner's list of 2026-12-14).
The stored flag is `merge_ready`, and its count is `merge_ready`; there is no other meaning of "ready".
`merge_ready` is true exactly when the pull request is:

- open and not a draft;
- `mergeable` `clean` for its current head and base (no conflict);
- with CI `success` on its head;
- with a Review 1 and a Review 2 comment that name the current head and report no defect, for every author (`agent_hub.pulls.derive.reviewed`, since #2451; before it, the Review 1 comment alone counted where `one_review_authors` of the repository's `.github/pr-guard.json` listed the author).

`merge_ready` states these facts; the A38 guard's status stays the authority for a merge.
Since [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) the waiver of `one_review_authors` lets no pull request merge: every merge needs Review 1 and a defect-free Review 2 of the merged head.
Since #2451 `merge_ready` takes that same rule, so no page or answer shows a pull request ready to merge that the merge refuses for its reviews; the waiver stays the Ready rule's alone (ADR-1153 decision 1).
Changed on 2026-12-30: which reviews Ready and a merge need, and who still reads `one_review_authors`, is in `docs/a38.md`, "Which reviews Ready and a merge need", alone; `merge_ready` keeps asking for both reviews.
Changed by #4602: the column keeps these facts, and a read answers `merge_ready`, its class and its count only while the hub's stored merge decision holds nothing; `merge_hold` names the condition otherwise ([ADR-1869](1869-e93-agent-db-authority-implementation.md) section 7).
A row the reader wrote under the waiver before differs from what its facts give and is read again at the next reconciliation (`agent_hub.pulls.reader._differs`).
A `core_pull` row whose review counts nobody read after the merge (one written only from the merge's delivery) is written with `written_by` `delivery`, and the reader writes it again once it read the review comments of the merged head (ADR-1153, decision point 4).

**The classes** of ADR-1035 section 6 stay, in their order, with one change: class 6 `ready` is replaced by `merge_ready`, which takes exactly the criterion above instead of "CI success or no checks, mergeable, review not `CHANGES_REQUESTED`" (ADR-1035 section 6 amended).
The fields the hub reads and stores for them: the head branch (`release`), `labels` and the title (`superseded`), `isDraft` (`draft`), `mergeable` (`conflict`), the state of the head's `statusCheckRollup` (`red`), the fields of `merge_ready` above, and everything else is `waiting`.
GitHub's `reviewDecision` is stored for display and decides no class.

### 6. The responsible task

The `pr_link` tags of ADR-608 are HMACs under workgroup keys the hub does not hold, so they cannot name a clear pull request.
The hub joins a core pull request to its task from three sources, the first that applies:

1. **Operation**: when a device registers a pull request involvement (`POST /v1/device/pr-involvement`, ADR-650) for an operation on a core repository, it adds `pull: {repo, number}` in the clear; the hub writes `hub.core_pull_task` (task, session, operation, role, time).
   The device learns the list of core repositories from `GET /v1/device/core-repos` (the hub decides, E-76); for every other repository nothing changes and only the sealed tag is sent.
   Amended 2026-12-22 by decision D-2 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md): the list also names every repository the core organization's installation reaches, and the device sends `pull` for those too; the hub writes `hub.core_pull_task` only for a listed coordinated core repository and keeps every sent `pull` with the row's tag in `hub.pr_link_pull` (repository and number).
2. **Title**: a title that starts with the first 8 hex digits of a task ID of the organization and ` - ` (the convention of the organization's pull requests), when exactly one task of the organization matches; `source: "title"`.
3. **None**: the answer says `task: null`.

**The responsible task** follows the owner's requirement of 2026-12-14, point 3, verbatim: "The responsible task per pull request (the task that created it, else the newest open task that pushed to it)".
The set of working roles is the conflict watch's `WORKING_ROLES` (`agent_hub.contexts.watch`, ADR-608: `created`, `adopted`, `pushed`, `rebased`, `resolved_conflicts`, `asked`).
The first rule that applies decides, and the answer names it as `via`:

1. `created`: the task of the newest row of role `created`, while that task is not closed.
2. `working`: the newest open task with a row in a working role; a row of another role alone (`read`, `commented`, `reviewed`, `updated`, `merged`) never makes a task responsible.
3. `created_closed`: the closed task of the newest row of role `created`, with `living` false.
4. `title`: the task of the newest row of source `title`, else the one task the stored title's prefix matches.
5. Otherwise the answer says `task: null`.

A row whose task no longer exists is skipped.
The answer carries the task's number, state, `last_activity_at` and `living` (ADR-1035 section 6) and `via`.
Privacy effect: for the core repositories only, the hub sees which task worked on which pull request; for every other repository the link stays sealed as before.
Amended 2026-12-22 by decision D-2 of ADR-1316: for a named link of another repository the installation reaches, `hub.pr_link_pull` keeps the repository, the number and the hub's own read of it (`open`, `merged`, `closed`), so the hub sees which link names which pull request there too; the tag and the sealed body stay sealed, and the hub keeps no title, branch, head or path of such a pull request.

**The stored responsible task** (amendment of 2026-12-22, pull request #2094, ADR-1191 V47): the owner's rule that longer work leaves the request path ("Every hub call within 100 ms").

- Every pull request keeps its responsible task in `hub.core_pull.responsible_task` (migration `20261222190503_core_pull_responsible_task`): the task of the rules above, null where none applies.
- The filter by responsible person of the Pull Requests page reads it by the partial index `core_pull_open_responsible` for the person's tasks: the counts, the list of one repository and the list of every open pull request (ADR-1516 sections 6, 10 and 11).
- Before, each such request ran the rule over every open pull request of the overview setting, or over the person's, and took up to 154 ms on one core beside a backlog of the read log.
- The database keeps the column in the transaction of every write of its inputs, as it keeps `claimed`: a pull request written or its title changed, a link written, a task closed or opened again, a task created whose prefix a title names, and a repository's `coordinated` changed.
- So a read sees the rule's task at its own snapshot, never an older value: there is no staleness bound and no fallback to the rule.
- The links are append-only, and the hub deletes no task and moves none to another organization, so nothing else changes the inputs.
- The writes keep the lock order of `20261214231556_core_pull_claimed`, with a link of role `created` now taking its task's lock shared, as a working link does.
- A new lock of an organization and a task prefix comes between the task and the repositories: the audit lock, the task, the prefix, the repositories, the rows.
- A task's insert takes the prefix's lock exclusive before it looks for pull requests of its prefix; a writer of a title with a prefix takes it shared before the repository's lock (`tasks.lock_claims` with the title), so a title and a new task of its prefix never miss each other.
- The prefix's lock is one of 256 in all (`hub.core_pull_title_lock`, the hash of the organization and the prefix together modulo 256), which the triggers and `tasks.lock_claims` take alike: a transaction that writes many tasks or titles holds at most 256 of them, whatever the number of organizations, never one per task, and two prefixes of one bucket only wait for each other.
- A backup restore, alone on the database, takes no prefix lock, as it takes no task lock.
- The sync of the list takes the locks of every repository whose `coordinated` it changes in the order of their keys before its first change (`sync.write_list`), as a close takes them, so the two never wait for each other.
  Since 2026-12-31 it locks the organization's rows of `core_repo` before them ([ADR-3826](3826-the-hub-judges-the-database-change-notice.md), third amendment).
- The column is derived, so a change of it alone keeps no version (a bump column of `hub.keep_row()`, E-66); the migration fills it for every existing pull request.
- For the same reason a change of it alone moves no `changed_at` (ADR-1316 P5, `hub.core_pull_changed()`), the back-fill included; a changed title still does.
- `agent_hub.pulls.tasks.responsible` and the read routes of section 7 still apply the rule itself: they also answer how the task was found (`via`, `role`, `at`), and `test_pull_overview.py` compares the stored task with that answer after every kind of change.

### 7. The read: one indexed query, below 100 ms

- `GET /v1/orgs/{org}/pulls/summary`: per core repository and in total the counts `open`, `draft`, `conflict`, `red`, `merge_ready`, `superseded`, `release`, `open_issues`, the CI of the listed branches, `read_at`, `read_error` and the reader's state.
- `GET /v1/orgs/{org}/pulls?repo=&state=&class=&mergeable=&merge_ready=&release=&author=&task=none`: the pull requests with every field of section 4 and their task; with `repo` and `counted_as` those of a count of [ADR-2895](2895-the-overview-page-of-a-github-owner.md).
- `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`: one pull request with its checks and review comments.
- `GET /v1/orgs/{org}/pulls/changes?since=&after=`: the change feed of `hub.core_pull_change`, 1000 per page.
- Right: member of the organization; the counts and lists are computed by the hub from columns written at write time (class, `counted`, `merge_ready`, `ci`, `mergeable`), so a read is one statement over at most a few thousand rows.
- Indexes: `core_pull (repo_id, number)` unique; partial `core_pull (repo_id, class) WHERE state = 'open'`; `core_pull (head_sha)`; `core_pull_task (repo_id, number, at DESC)`; `core_pull_change (at, id)`.
- A test seeds 50 repositories with 1,000 open pull requests and checks the p95 of 200 calls of each route below 100 ms in the hub's process; in production each route's duration is written to the histogram `agent_hub_pulls_read_seconds` (textfile of the hub's metrics) and alerted at p95 above 100 ms.
  These bounds at the 95th percentile are open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).
- The web page `/o/:org/repos` (ADR-1035 section 7), `agent-platform repo overview` and the orchestrator read these routes; they open nothing and compute nothing (E-58).
- Live: after every write that changes an answer the hub sends the frame `pulls` (`{org_id}`) to the readers of the organization.

### 8. Clear and sealed

The owner's decision is the authority: the state of the core repositories' pull requests lies in the hub's database, in the clear, so the hub can answer it within 100 ms.
In the clear, every column of section 4:

- per repository: its name (also of a private core repository), alias, GitHub's ID, whether it is private, its default branch, the times it was listed and unlisted, the time, error and reader state of its newest read, the count of open issues;
  the details of its reader state: the reconciliation interval (`reconcile_seconds`) while `ok` and the reset time (`reader_reset_at`) while `throttled`;
  the GitHub logins of the one-review waiver of its `.github/pr-guard.json` (`one_review_authors`);
- per listed branch: its name, head SHA, CI state and counts, the time of its read, the times it was listed and unlisted;
- per pull request: number, title, author, the names of its labels, draft, state, base and head branch, head SHA, who merged it, GitHub's times, GitHub's review decision (`reviewDecision`);
  the merge state with the SHAs it was computed for, the CI of the head with its counts, the A38 review state, the count of comments and the newest comment's ID, author and time, `release`, `counted`, `merge_ready`, the class, and what wrote the row when;
- per check suite, check run and commit status of such a head: head SHA, kind, name, workflow, status, conclusion, GitHub's ID, times, and in a row from before ADR-4554 whether it was a heavy suite;
- per A38 review comment: its ID, pull request, run, the head it names, the result and number of defects, its author and its time;
- every change with its old and new value, time and cause, and the task link of section 6 (task, session, operation, role, source, time).
Readable by: every member of the organization of `AGENT_HUB_CORE_REPOS_ORG`, also for a private core repository.
Amended on 2026-12-28 by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md): readable by the members of a workgroup the repository is assigned to, and by admins of the organization; everybody else gets the answer of an unknown repository.
Not stored at all: the texts of section 4.
Everything else stays as 04-crypto.md section 7 says, also every repository that is not a core repository.
Amended on 2026-12-22 (ADR-1316 D-2, contracts/changes/PR-LINK-PULLS.md): of a linked pull request of any repository
the hub also keeps, in the clear, its repository and number with the link's tag and its own read of whether it is
open, merged or closed (`hub.pr_link_pull`); no row of `core_pull` and no task link of section 6 is written for it, and
it is shown to nobody but as the state of the link.

### 9. What happens to ADR-1035's parts

Retired, sections 1 to 5 and 9 as a whole: the watched list (`hub.repo_watch`, its routes, `agent-platform repo watch`), the executor's assignment and report (`GET`/`POST /v1/device/repo-overview`, `agent_runner/github/overview.py`), the sealing of section 5 and the feature switch `repo_overview`.
Their tables stay with their rows (E-66) and are no longer written.
The code of the executor's assignment and report is removed (2026-12-15): `agent_runner/github/overview.py`, both device routes, the device hint `repo_overview` and the runner's feature `central.repo_overview`.

Section 6 (classes and counts):

- Kept: the counting rule (`counted`), the classes `release`, `superseded`, `draft`, `conflict`, `red` and `waiting` in their order, the counts per repository and in total, `blocked` for a red `develop` or `staging`, and that the client computes no figure.
- Replaced: the classes decided by the executor are computed by the hub at write time (section 5); class 6 and the count `ready` are `merge_ready` (section 5); the task join over the `pr_link` tags is the clear join of section 6.

Section 7 (the page):

- Kept: the page `/o/:org/repos` with one row per repository, the total row, the two summary figures, the marking of a red `develop` or `staging`, the list of a repository's pull requests with its filters, and the links to GitHub and to each task.
- Replaced: a repository is addressed by its name (`/o/:org/repos/:owner/:name`) instead of `:watch`; the class filter value `ready` is `merge_ready`; the frame `repo_overview` (`{org_id, wg_id}`, per workgroup) is the frame `pulls` (`{org_id}`, section 7).
- Retired: `/o/:org/repos/manage`, because the list comes from `docs/a38.md` (section 1).

Section 8 (the read):

- Kept: one call answers sessions and the orchestrator; the CLI `agent-platform repo overview` with `--repo`, `--summary`, `--fields`, `--class`, `--author`, `--no-task`, `--release`, `--since`, without a GitHub token.
- Replaced: `GET /v1/orgs/{org}/repo-overview` with `watch=`, `pulls=1` and the sealed bodies is replaced by the clear routes per organization of section 7 (`/pulls/summary`, `/pulls`, `/pulls/{owner}/{name}/{number}`, `/pulls/changes`); the CLI reads them and opens no key and no watched list.

Section 10 (the owner's checklist): retired as a whole; `agent-platform repo watch add` is gone, and the owner's steps are those of the runbook `hub-operation.md` section 2.1.

## Rules this decision changes

- **[E-62](../KONZEPT.md#e-62)** ("Die Hub-Anwendung bleibt blind"): the hub holds one more read credential of its own, the private key of the read-only GitHub App, beside the login at the log store (ADR-775), and sees the pull requests of the core repositories in the clear.
  The rule's core stays: no runner device reads GitHub for this, and no credential reaches a runner.
- **[E-67](../KONZEPT.md#e-67)** ("Wenn etwas auf GitHub ist, muss es nicht bei uns in der Datenbank sein"): for the core repositories the hub keeps the current state of every pull request, because the owner requires it within 100 ms; the texts stay at GitHub only.
- **04-crypto.md section 7**: a new row "Pull requests of the core repositories (ADR-1137)" with the fields of section 8 and the App's key in the hub's environment; the row of ADR-1035 is retired (no longer written); the row of ADR-798 addendum 1 names the hand-off in memory to the hub's reader.
- **[ADR-538](538-a-runner-is-only-hardware.md)**: the read of the core repositories' pull requests is no function of the central executor; it runs in the hub.
- **[ADR-798](798-github-limit-never-holds-up-work.md) addendum 1**: the event `pull_request_review_comment` is added, and the hub hands the routed fields of a core repository's delivery to its own reader besides the feed.
  The owner's option A of 2026-12-09 ("the hub stores no repository, SHA, number or state in plaintext", A1.3a) stays for the stored deliveries and for every other repository; for the core repositories the decision of 2026-12-14 is the younger one ([E-01](../KONZEPT.md#e-01)).
  Amended 2026-12-22 by decision D-2 of ADR-1316: a linked pull request named into `hub.pr_link_pull` keeps its repository, number and state (`open`, `merged`, `closed`) in plaintext for every repository the installation reaches.
  `hub.installation_reach` keeps the names of the repositories the installation reaches (no pull request data); option A still covers the stored deliveries, every SHA, title, branch and path of such a pull request and every pull request no link names.
- **[ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md)** and [ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md): a device's involvement row of a core repository carries the repository and number in the clear.
- **[A25](../KONZEPT.md#a-25)** ("die Hub-Anwendung bleibt blind ..., bis der Auftraggeber anders entscheidet") and [§5 Punkt 2](../KONZEPT.md#k-5-b2): the owner decided otherwise for the pull requests of the core repositories.
  A25 carries the note "Geändert durch E-83"; §5 Punkt 2 belongs to Part A, whose wording stays as the owner wrote it (`tests/platform/test_konzept.py`), so E-83's "Bezug" records its change.
- **key-model.md KM-36** (the hub never holds a credential value, its operator settings aside): the private key of the read-only GitHub App is named as an exception beside the database credentials and the log store login of ADR-775; the row of [E-78](../KONZEPT.md#e-78) in key-model.md and its section on what the hub sees carry the same note.
- **[ADR-003](003-zero-knowledge-hub.md)** (zero-knowledge hub; GitHub is called only from the execution device): a second exception beside ADR-775.
- **PLATFORM-DESIGN.md** section 1 and **spec/00-overview.md** (the picture, HUB in section 2, boundary B6 and the trust statement of section 3, the term "Hub"): the same second exception.
- Every other statement that the hub holds no credential, stays blind or never sees a repository in the clear carries a note naming E-83 and this ADR:
  - **CONTRIBUTING.md** (the hub application stays blind), **CUTOVER.md** (zero knowledge in production), the runbook **hub-operation.md** section 1, **spec/02-data-model.md** (`github_delivery`);
  - [ADR-084](084-fix-conflicts-by-merge-commit.md), [ADR-094](094-rights-profiles-and-agent-roles.md), [ADR-107](107-captured-tasks.md), [ADR-387](387-tasks-the-system-books-as-completed.md), [ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md);
  - [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md), [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md), ADR-1035 (context and rejected alternative) and `runner-logic-inventory/credentials.md`.
The documents of these rules are changed with this ADR (pull request #1137): `KONZEPT.md` rule [E-83](../KONZEPT.md#e-83) with the decision's text and notes under E-62 and E-67, `04-crypto.md` section 7, the amendment lines of ADR-538 and ADR-798, the runbook `hub-operation.md` section 2.1, `spec/01-requirements.md` and `key-model.md`.

## Coordination with open pull requests

- **#1088** (automatic resolution of merge conflicts, task 01a27394): it uses this central state and reads nothing of its own at GitHub for it.
  It is triggered by a row of `hub.core_pull_change` of kind `mergeable` whose new value is `conflict`, and it finds the open conflicts with the hub's read `mergeable=conflict` (section 7).
  It waits for the reader and the read routes.
- **#1117** (a personal list of ignored pull requests): it is re-keyed from the tags the client computed and sealed onto `hub.core_pull` (its ID, or repository and number), and the hub filters the ignored ones out of the reader's answer (`ignored=0`, the default for the page).
  Done in #1117 after the read routes: `hub.core_pull_ignore` on the row of `hub.core_pull`, the routes `/v1/orgs/{org}/pulls/ignores`, and `ignored` of the list, the feed, the summary and one pull request (ADR-1035 amendment 1).
- **#1107**, **#1116**, **#1123** (device reader errors, the task over sealed link tags, the executor's retry of an unknown merge state) are superseded by this ADR's reader, task join and merge-state rule.

## Rejected alternatives

- **ADR-1035's executor**: no central certificate exists in any environment, and the owner wants nothing on another device.
- **The organization's GitHub identity of a workgroup or a person's token**: write rights, bound to a person, and the hub would have to open a credential record it cannot open.
- **A personal access token of a machine user**: broader than the App's per-repository read permissions, bound to an account, not rotated by GitHub.
- **Webhooks only, without reconciliation**: a lost delivery would stay wrong until the next change; the merge state is never delivered by a webhook.
- **Storing only the deliveries' payloads**: the merge state, the CI rollup and the review results are in no payload.
  Amended on 2026-12-22: only the merge state is in no payload; the CI rollup follows from the `check_run`, `check_suite` and `status` deliveries and the review results from the `issue_comment` deliveries, which [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) proposes to use.
- **The list as a database table edited by an admin**: the owner requires every core repository without a manual step; the document is the one place that declares them.

## Consequences

- The hub answers "how many open", "which conflict", "which are ready to merge" and the full list for every core repository in one call below 100 ms, without any device.
- A change at GitHub is in the hub's database within seconds while webhooks are delivered, and within about 65 seconds without them.
- The hub holds a GitHub App key that reads the code of the installed repositories; its loss lets a reader read those repositories until the key is revoked at GitHub.
- About 3,360 of at least 5,000 GraphQL points per hour of the App's installation are used at a busy hour of 60 pushes (section 3); CI deliveries cost no point.
  The stage check of TASK-GLANCE adds at most 600 points per hour and only while at least 1,000 points remain (section 3).
- Seven small tables more; their size shows in `agent_hub_table_bytes`.
