# ADR-2939: The facts a merge waits for are built by the event, beside the reader

Status: Accepted (2026-12-26), on the owner's order of 2026-12-26: "stelle jetzt sicher dass der hub zuverlässig merged".
It amends [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 3 and [ADR-695](695-auto-merge-per-task-and-pull-request.md) section 10 point 9.

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: a second job of the hub builds the facts of the pull requests a merge waits for as soon as a delivery or a review record changed them, several at once.
  It decides each of them right after its build and wakes the job that merges, so a merge starts within 5 seconds after its last condition.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The hub decides a merge only on facts it built after the newest change of the pull request.
- The reader built them inside its own pass, one after the other, each with thirty to forty reads of GitHub in a row, beside its reconciliations and the queued reads.
- A push to a base makes the facts of every open pull request of that base old at once.
- On 2026-12-26 the checks of DFXswiss/app#2444 changed at 14:15 UTC, and at 14:26 its facts were still those of 13:57: it waited in the queue behind the others.
- The decision, the hub's Ready and the merge ran in jobs of their own every 5 to 10 seconds, so even fresh facts took up to 25 seconds to become a merge.

## Decision

1. The job `pulls.ready` builds what a merge waits for: the pull request of a live merge request, a finished one, one with a new head, and one with a clean Review 1 of its head.
   The reader still builds everything, these included, so the job is no condition of anything.
2. A delivery or a review record that changed a pull request names it (`agent_hub.pulls.told`) and begins a pass of the job at once.
   Named pull requests come before those a push to the base changed.
   Amended on 2026-12-27 (#3536): a check that ended names its pull requests also when the CI state of the head stayed the same, because the merge may wait for that check alone; GitHub is asked nothing for it.
   Amended on 2026-12-28 (#3568): a check that fails on a head with a clean Review 1 is built at once as well, until the kept facts say so, because a decision would otherwise still find them without a failed check (`hubfacts._REDDENED`).
   Amended on 2027-01-02 (#5917): while the checks of a head run, a step of one of them alone is no longer a build of its own ("No build per step of a check" below).
   This limits the amendment of 2026-12-27: a check that ended beside others still names its pull requests, but their facts are built at once only for a live merge request, an ordered Ready, a failure, the end of the light checks or the end of all checks, and else up to 95 seconds after the last build plus the queue and the build.
   The amendment of 2026-12-28 stays whole: a check that fails is built at once.
   Amended on 2027-01-02 (#5550): a draft for which the hub ordered a Ready that is not written yet is built at once after a change as well, whatever its checks say and also while the budget is low (`hubfacts._ORDERED`).
   The job that writes the Ready begins right after the facts of a draft are kept, whether this job or the reader built them.
   The commit of the order begins both jobs and names the pull request again, whichever path recorded it (`hubdecide.begin_ready`): a change before that commit was an event without an order, which the builder had already left to the reader.
   Where no running loop of a job takes one of these events, the hub logs it as lost with the pull request ([E-105](../KONZEPT.md#e-105)).
   Ready asks no check, but a failed one left these facts to the reader: DFXswiss/app#2723 was ordered out of draft at 00:04 UTC with a failed check and was still a draft when a person merged it at 00:09.
   The order makes no facts due by itself (point 7): it only moves a changed pull request forward.
   Such a pull request never waits for its checks either: the rule of #5917 exempts every ordered and unwritten Ready (`hubfacts._READY_OWED`, which holds wherever `_ORDERED` does).
3. Up to four builds run at once, each on answers it asked for beside each other: the hub remembers which reads the newest build of the repository needed and sends the same ones for the next build together.
   A build checks and decides as before; a remembered read that is missing or fails only costs time.
4. The job reads with a client of its own under the reader's rate guard: one budget, one hold.
5. Two builds of one pull request may overlap, and the facts of the older state never replace the newer ones.
6. Each build is decided right after it was kept, and the jobs that write the Ready and the merge begin at once (`agent_hub.jobs.wake`).
   Their intervals stay as the net for a lost event.
   Amended on 2026-12-27 ([ADR-3487](3487-a-finished-pull-request-is-decided-at-once.md)): the reader decides right after each of its own builds as well, and the coordinator's step of the pull request's tasks follows the decision.
   Amended on 2026-12-27 (#3536): a decision a device's report made wakes them as well, and a wake also ends the delay before a job's first pass after a start of the hub.
7. The job builds facts that stay missing or expire without a new event again by itself, because no event would do it.
   DFXswiss/agent#2924 had a clean Review 1, green checks and no conflict on 2026-12-26, and its Ready was refused `facts_unavailable` five times in six minutes.
   - A build that failed, and one that could not read who holds the draft, is built again at once, then after 4, 15 and 60 seconds, and no more until the pull request changes.
     Before, a failed build waited 60 seconds and an unread hold up to five minutes.
     The job is woken when such a build is due, not when it is noted (amended on 2026-12-27, #3536).
     That holds for every head with a clean Review 1, also one with a failed check (amended on 2026-12-28).
   - The facts of a reviewed pull request are renewed three minutes before they are too old to decide on, also while the budget is low (amended on 2026-12-27, #3336).
   - Facts built over a read that failed for a moment (`timeout`, `unreachable`, `unavailable`) are built again at the same times (#3336).
     Such a read leaves a failing value, for example `checks` `failure` or no merge method, and it stood until the facts aged.
   - Facts whose merge state GitHub had not computed yet are built again at the same times, and no merge is decided on them (ADR-3487).
   - A refused or deferred Ready asks for nothing: a blocked approval never causes a read ([E-93](../KONZEPT.md#e-93), points 3 and 4).
   - After such a build the hub decides, writes the Ready and merges by itself; the session need not ask again.
8. While a pull request has no fresh facts, its waiting reason names the condition the hub's own row shows as missing: `not_admin`, `draft`, `review1`, `review2`, `checks` or `not_mergeable`.
   `not_read_yet` stays for a pull request whose row shows none.

## Consequences

- No condition of a merge changes: the same rules decide on the same facts, only earlier.
- A build sends at most a few reads more: a remembered read it no longer needs, and up to three more looks at a pull request whose merge state GitHub still computes.
  Since ADR-3487 the reader's builds take these looks as well.
- More builds run in the same time, all within the one guard: below 1,000 remaining points the job builds one at a time, below 200 none.
  The job looks at the points before it takes each pull request.
- Amended on 2026-12-27: the job builds less while less than half of one of the installation's two quotas, REST (`core`) or GraphQL (`graphql`), is left (`agent_hub.pulls.ready.RESERVE`).
  The installation's quota is also the one the sessions' operations spend, and the job had no bound above 1,000 points.
  On 2026-12-26 from 23:00 to 23:17 UTC it sent 4,681 counted requests of the 7,850 of the hour, and since its release at 19:28 UTC the quota was spent before the end of every hour.
  Below the reserve the job first built nothing and left these pull requests to the reader.
  Amended on 2026-12-27 (#3336): below the reserve, and below 1,000 points, it builds only a pull request with a live merge request, or one with the clean reviews its base needs, no failed check and no conflict (`hubfacts._AWAITED`).
  Amended on 2027-01-02: and one whose ordered Ready waits for these facts (point 2).
  Amended on 2026-12-28: and the open release pull request `staging` -> `main` of DFXswiss/agent ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 15).
  A pull request whose checks still run is among them: the hub's row does not say whether a check that runs is one the merge needs, and leaving it out would hold back a merge that needs only the others.
  Only the pause below 200 points stops it.
  The reader builds one at a time, the changes first, and renews nothing below 1,000 points.
  So from 13:38 to 14:07 UTC on 2026-12-27 the finished DFXswiss/packages#423, #419 and DFXswiss/app#2476 had no fresh facts, every decision on them was `unknown`, and a person merged them.
- Amended on 2026-12-27 (#3107): a build no longer asks what another build already knows ("Requests of a build" below).
- Amended on 2026-12-27: the hub counts every build by its trigger and by what the mirror proved ("What a build cost and why it ran" below).
  `core` itself is two separate budgets, split by endpoint family, each with its own window ([ADR-1914](1914-every-github-quota-wait-is-a-defect.md)); the tightest live window of each resource decides (`RateGuard.left_below`), as a share of its own limit.
  Until #3241 the guard kept one reading for everything, the one that resets last, so the reserve did not engage in production.
  On 2026-12-27 from 10:01 to 10:05 UTC `core` budget 1 fell from 3,551 to 2,820 of 7,850, below the reserve, while the guard held the fresh budget 2 (reset 11:00:57).
  The job went on with about 135 counted requests a minute, 70 of them in budget 1.
  In the hour from 09:00 UTC the hub alone spent 6,970 of budget 2 (`pulls.ready` 4,895, `pulls.read` 2,075) and 4,506 of budget 1.
- Amended on 2027-01-02 (#5917): while the checks of a head run, what the hub shows of its facts follows the newest step of a check by up to 95 seconds plus the queue and the build ("No build per step of a check" below).
  A merge that is not requested yet and waits for one check alone while others run (point 2, amendment of 2026-12-27) is decided that much later, too.
- No endpoint of the API waits for any of this; it all runs in jobs.
- A restart loses the names and the remembered reads: the first build of each repository after it is as slow as before.

## Every open pull request within 900 seconds

Added on 2026-12-30 (#4580).
The aged facts of a pull request that cannot be merged, a draft for example, were the last rank of the reader (`hubfacts._RANK`) and had no turn of their own.
On that day 58 of 80 open pull requests were drafts, the facts of 51 were older than ten minutes, and the page of their merge conditions showed almost nothing.

1. **The bound**: the kept facts of every open pull request are at most 900 seconds old in the background (`hubfacts.BOUND_S`).
   A merge still needs facts of at most 600 seconds (`MAX_AGE_S`); that bound did not change.
2. **The arithmetic**: the bound needs at least 5.3 builds a minute for 80 pull requests (80 in 900 seconds).
   The job of point 4 builds facts already from 600 seconds on, so it makes up to 8 a minute (80 in 600 seconds).
   At 11.5 counted requests per kept build (2026-12-27, below) that is at most about 5,500 an hour, 35 % of the two `core` budgets of 7,850 each.
   No limit per minute stands beside it.
   The facts of a pull request are overdue again only 600 seconds after its build, so also after a pause, when all 80 are overdue at once, they cost one build each, about 920 requests.
   The budget holds, because the job makes none of these builds while less than half of one of the budgets is left: they never take what the merges and the operations of the sessions need.
3. **The turn**: facts older than 600 seconds (`OVERDUE_S`) come on the reader's turn of the renewals, every second build, after the finished and reviewed pull requests and before the mere changes, the oldest first.
   A failed build that nothing changed since is tried again on that turn as well.
4. **The job `pulls.ready`** builds up to two of them per pass (`OVERDUE_PER_CALL`), only while nothing a merge waits for is due and never below its reserve.
   The reader alone builds one at a time, about 4.3 a minute on 2026-12-27, and only every second one is a renewal.
5. **A low budget**: below the job's reserve only the reader's turns are left, about two builds a minute.
   Below 1,000 points the reader gives one build a minute to a renewal or to overdue facts (`SLOW_RENEW_S`), before none; below 200 points nothing is read.
   The bound may break in all three cases.
6. **The report**: facts nothing changed since count as waiting from 780 seconds on, so a breach of the bound shows in the same gauge, error and alert as a late change.
   A pull request that becomes due with older facts, because its repository can be read again or a task names it again, waits from then on and not since that age; so does every one after a start of the hub.

The page of the merge conditions says which facts are read again by the flag the job `evaluation.decide` stores when they age or are outdated, never by comparing their age itself ([ADR-1869](1869-e93-agent-db-authority-implementation.md) decision 1, amended on 2026-12-31, #4664).
A build that was kept or failed names its pull request to that job after its commit, so an open page shows what the build says in under one second and not with the job's next cycle ([E-105](../KONZEPT.md#e-105), #4848).

A change of `changed_at` that no merge fact stands behind still causes a build (86 of 234 repeated builds on 2026-12-27).
None of its causes could be left out without loosening the decision:

- `mergeable_pending_since` alone: after a second push to the base while the merge state is already open (`handoff._push` moves nothing then), it is the first sign that makes the facts of the first push old.
- `updated_at` alone: the only sign of an edited text whose delivery was lost.
- A `check_suite` row: the only sign of a workflow that failed before it made a check run.
- `mergeable_current` alone: the push to the base itself.

## Requests of a build

Added on 2026-12-27 with #3107, on the owner's order that the facts of a merge come from the webhook mirror and not from GitHub.

On 2026-12-26 from 23:00 to 23:24 UTC the job sent 1,352 requests of `GET /repos/{r}/pulls/{n}` alone, 840 of them counted.
In the same 24 minutes it sent 1,016 counted comparisons and 1,214 counted reads of check runs, and 4,208 free reads of files.

1. What the SHAs of a read fix is asked once per process (`hubfacts.SETTLED`): a commit, a comparison of two commits, a git tree, a file or directory at a commit.
   Only what the rules read of a commit or a comparison is kept, never code ([E-67](../KONZEPT.md#e-67)).
   Before, the texts and signatures of up to 250 commits stayed in each comparison, so 16 MiB held only a few dozen of them.
2. A push to a base costs one comparison for all of its open pull requests.
   The comparison of the old base with the new one proves that the merge base and the files of a head stay the same, when the new base descends from the old one and none of its new commits is a commit of the head.
   Where it does not prove that, the pair of the pull request is asked as before.
3. The repository and the rules of a branch are asked at most once in 300 seconds, and again after a delivery of `repository`, `repository_ruleset` or `branch_protection_rule`.
   Amended on 2026-12-27 (#3336): GitHub names the allowed merge methods of a repository in REST only to a token that may write contents, which the reader's never may.
   Where the answer names none of them, the build asks GraphQL for the three settings, shared in the same way (`rules.methods.SETTINGS_QUERY`).
   Before, a repository whose branch rules name no methods had none at all, so the hub never merged there (reason `merge_method`).
   Amended on 2026-12-28 (#3801): a private repository on GitHub Free can have no rules, and GitHub answers that read with `403` and "Upgrade to GitHub Pro".
   That answer means no rule (`rules.methods.without_rules`), so the settings decide; before, it counted as unread and gave the same reason for ever.
4. A file or directory of a branch is asked once per tip of the branch.
   A tip is proven when the newest delivered push and the reader's own read name the same commit, the reader's last reconciliation is at most 120 seconds old and the hub merges nothing into the branch right now.
   Without a proven tip, and for the migrations of a base, GitHub is asked as before.
5. The webhook mirror answers the pull request's comments, reviews and draft events, the checks of its head and of GitHub's merge commit, and whether the head moved during the build (`agent_hub.automerge.mirrored`).
   The push that set the head is asked at GitHub once per head and then kept.
   The mirror answers only while all of this holds; else the build asks GitHub, as before:
   - no rebuild of the mirror runs, and every delivery stored before the build is projected (the build waits at most 2 seconds for it);
   - the delivery ledger compared every webhook with GitHub's own list, and none of the events that carry these facts is missing for the repository.
     Amended on 2026-12-31 (#4715): an open gap that names another repository holds no build any more; one that names this repository or none does, until it is closed.
     Before, any open gap of any repository stopped the mirror for every pull request, so 71 gaps of five repositories the hub does not read stopped it for days.
     A gap whose content no hook of the hub is proven for ([ADR-2032](2032-webhook-deliveries-replace-github-reads.md)) is one of those: it holds its own repository until it expires, and then counts as a lost delivery.
     Amended on 2027-01-01 (#4959, #4976): a gap whose delivery arrived holds the build until the projector wrote that delivery, also when it was stored after the build began, and a gap refused for its owner stays a lost delivery where the mirror holds its repository or where it names none.
     More than `ledger.MAX_MISSING` open gaps, a webhook not compared in time, a failed list and a due import still hold every repository;
   - the reader read the repository without an error at most 120 seconds ago, and its row and the mirror's name the same state, draft, head, base and checks;
   - comments, reviews, draft events, the workflow runs of the head and the checks of the merge commit: the mirror holds the delivery that opened the pull request, and no delivery of the repository with such a fact was lost since.
     A lost delivery is an open gap of the ledger, a gap closed without its delivery (`settled`, `expired`, `import`), or anything GitHub sent before the ledger's first walk or during a pause of more than three days (`gh_hook_health.unlisted_until`).
     Of the gaps closed without their delivery exactly two kinds are left out, and no other;
   - left out is a gap that names another repository (`gh_delivery_gap.repository_id`), whatever its reason.
     The ID comes from GitHub's own list, not from the payload or from the hook, so it shows that the delivery is not of this repository.
     The answer of the route is no such evidence: `403` (`owner`) says only that the hub refused, so an owner refusal that names this repository or none counts.
     A listed repository of a further installation ([ADR-2842](2842-the-hub-acts-through-further-installations-of-its-app.md)) and a transferred one are refused too.
     Until 2026-12-27 the route also refused a delivery of the hook's own owner with `403` when it could not read the owner, for example a review whose repository lacked the owner's login.
     It now refuses such a delivery as malformed (`400`, counted `owner_unread`), so the ledger keeps it as `request`, and `403` says that it read an owner, but another one or without an installation the platform bound.
     The gaps from before the ledger kept the repository name none, and nothing stored at their time shows their owner; which hooks the hub held then shows who signed, not whose repository it was.
     They therefore count for every repository, and a pull request opened before the last of them is asked at GitHub, as before.
     This ends by itself: a gap counts only for a pull request opened before it, for workflow runs and checks at most three days after it;
   - left out is a push refused for its size (`413`, `size`) once the reader made it good: it counts only until a reconciliation of the reader that began more than 65 seconds after it is complete.
     No fact of this list comes from a push: a new head of a pull request has a delivery of its own.
     The reconciliation reads the listed branches at GitHub, and a tip the newest delivered push does not name is not proven (point 4).
     Every other event refused for its size counts for good;
   - the same facts: the ledger also compared every webhook at least 65 seconds beyond the newest change of the pull request.
     The reader reads none of them, so nothing else shows that one was lost, and a build right after a change asks GitHub for them;
   - the workflow runs of the head and the checks of the merge commit: the ledger also looked that far beyond the newest check, status or workflow run of the commit.
     The reader's state and counts of a head leave workflow runs out, and a run that ends `startup_failure` has no check run at all, so its loss would leave a red head green;
   - a commit without a check, the head or the merge commit: the mirror stores nothing of it, no check run, no status, not even one that does not count (`agent/light-checks`), and no workflow run.
     A commit with a workflow run alone, for example one that ended `startup_failure`, waits as `action_required` or is still queued, is asked at GitHub, and the arrival of that run changes what a kept build is compared with;
   - whatever the head lacks, an empty list (of statuses also one with the hub's own alone) or the entry `agent/light-checks`: proven as its workflow runs are.
     The reader is no witness of it, because the hub fills the row of a head just pushed from deliveries as well;
   - the check runs and statuses of the head, since 2026-12-30 (#4451): no delivery of checks of the repository was given up, but one refused with `403` (`owner`).
     A failed run that was lost and that a newer pass of its name hides shows neither in the rows nor in the reader's state and counts.
     After such a loss, looked for from three days before the oldest stored row or the opening on, the build reads GitHub's lists of the check runs and statuses and judges the rows beside them, so in these two a row that holds the head still holds it.
     The workflow runs of the head and the check runs a rule asks for by name are GitHub's alone then.
     An ordinary head costs 5 counted requests more after a loss, or 2 more where its workflow runs were not proven before (11 where the loss also takes the proof of the lists above);
     a Ready asks the ledger for the loss itself and is built whole after one (ADR-3487, #4477).
     A loss the ledger has not looked for yet does not count here, because every build right after the end of a check would then ask GitHub ([ADR-2032](2032-webhook-deliveries-replace-github-reads.md), amendment of 2026-12-30);
   - all of this of the head also from three days before the opening on, since a branch can be pushed and checked before its pull request.
     A run of that head lost still earlier stays unseen until a build asks GitHub; no delivery says since when a commit exists;
   - comments: at least as many as the reader counts;
   - the checks of the merge commit: `hub.core_check` knows no check of it that the mirror lacks or holds with another result.
6. One read of `GET /repos/{r}/pulls/{n}` stays in each build: no delivery says whether GitHub can merge the pull request, nor names its merge commit.
   It is also the confirming read of [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) section 3.11.
   An approver's permission stays a request as well.
7. A pull request that is due although no input of its facts changed keeps them without a build and without a request (`agent_hub.automerge.unchanged`).
   The facts keep their true age: their time becomes the one up to which the ledger proves the mirror complete, never the time of the renewal.
   So an old green check stays as old as it is for every rule that reads that time, and a check of the merge commit that ran again after it still counts as a change.
   Only a mirror that proves every list and the checks of the head renews anything, and facts it cannot prove younger than `REBUILD_S` are built.
   Each build remembers what it was built from: the mirror's rows, the tips of the branches it read, the shared answers of the repository, and what it took from the hub's own tables.
   It is not remembered when it made any other read, when a read failed, or when GitHub's answer may still change without an event: a merge not computed yet, or a state other than `clean` or `dirty` for one that is no draft.
   Facts without the state of the base are built once more when the hub's base merge covers the pull request by then ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4, `basestate.owed`).
   A whole build runs at least once an hour all the same, and once after a restart.
   A merge of the hub leaves the base's tip unproven until its push shows, so the next migration is always judged on the base after the merge.
8. The builds of one pass share only answers about the repository, its branches and what a SHA fixes (`hubfacts.one_build`, follow-up of #3313).
   The checks, statuses and workflow runs of a commit and the lists of a pull request belong to the build that asked them.
   Two pull requests can have one head: before, the second build took the list of the first one for up to 30 seconds, missed a workflow run that arrived between them and said `light_missing`.
   Nothing built those facts again soon, because they were newer than the delivery of the run.
9. A Ready that changed nothing but the draft keeps the facts of its head with one read of the pull request (ADR-3487).

Measured with GitHub's double (`tests/platform/hub/automerge/test_hubfacts_unchanged.py`), all requests and behind them the counted ones:

| Build of one pull request | Before | Now |
|---|---|---|
| First, right after a change of the pull request | 26 / 25 | 23 / 23 |
| Again, nothing changed | 19 / 0 | 0 / 0 |
| A check goes from queued to running | 19 / 3 | 4 / 1, and 0 / 0 once the ledger looked beyond it |
| The check ends | 19 / 4 | 4 / 2 |
| A comment | 19 / 1 | 12 / 1 |
| A push to the base | 22 / 7 | 5 / 4, of which 3 are shared by all pull requests of the base |
| The reader's re-read after the push | 19 / 0 | 0 / 0 |

These figures of "Now" are those of a head that carries the entry of the light checks.
On a head whose mirror holds no entry and no other display of the hub, the first build, the two of the check and the one after a comment each also ask GitHub for the head's check runs, as the ledger has not proven that no delivery of a display was lost (`mirrored.Mirrored._entered`, #4392): 24 / 24, 5 / 2, 5 / 3 and 13 / 1.

One push to a base with 20 reviewed open pull requests, all of them built, together:

| Builds of all 20 | Before | Now |
|---|---|---|
| After the push | 307 / 102 | 26 / 23 |
| Once more after the base's tip settled | 285 / 0 | 21 / 0 |
| After the reader's re-read | 285 / 0 | 0 / 0 |
| Total | 877 / 102 | 47 / 23 |

The 23 counted requests are one `GET /repos/{r}/pulls/{n}` per pull request and 3 for the base.

## What a build cost and why it ran

Added on 2026-12-27, on the owner's order to find out beyond doubt where the remaining requests of `pulls.ready` and `pulls.read` come from.
The hub counted its requests per job, endpoint and outcome only ([ADR-1914](1914-every-github-quota-wait-is-a-defect.md), addendum G3), which cannot say which builds spend them.

Measured in production on 2026-12-27 from 15:15:23 to 15:35:20 UTC:

- 356 kept builds of 122 pull requests.
  `pulls.ready` sent 2,846 counted requests and got 2,788 answers `304`, `pulls.read` 1,233 and 571: 11.5 counted requests per kept build.
- 234 of the builds followed an earlier one in the window, 61 of them less than 30 seconds later:

| Why the pull request was built again | Builds |
|---|---|
| A new head | 31 |
| A recorded change (`hub.core_pull_change`: 34 `ci`, 9 `mergeable`, 36 `review`, `class` or `draft`) | 79 |
| Only `changed_at` moved, no recorded change | 86 |
| The facts aged | 26 |
| None of these: asked once more | 12 |

- The mirror proved 43 of 153 open pull requests whole.
  Of the others, 61 can never be proven, because a delivery was given up since their opening.
  These were deliveries refused with 403 (`owner`) without a repository until the release of 12:40 UTC, and pushes refused for their size with 413 (`settled`, `size`).
  30 were opened before the mirror, 9 before the ledger's first floor, and of 9 the reader and the mirror count different checks.
- The reader's last reconciliation of dfxswiss/agent was 35 to 125 seconds old and of dfxswiss/backend 49 to 162, while the mirror answers only up to 120 (`mirrored.RECONCILED_S`).

These figures came from one probe of twenty minutes.
The hub therefore counts every build itself (`agent_hub.automerge.buildhours`):

1. Each pull request one of the two jobs takes counts once, from the question to the mirror to the kept facts, a renewal without a build included.
2. The row is the hour with six labels, all fixed words of the hub, never a repository, a number or a name:
   - `job`: `pulls.read` or `pulls.ready`;
   - `trigger`: `moved` (no facts of this head), `changed`, `aged`, `renewal` (aged, on a renewal's turn), `asked` (asked once more) or `retry` (the last build failed and nothing changed since);
   - `mirror`: `whole`, `part`, `none`, or `checks` (nothing, but the checks of a draft's head came from the hub's rows);
   - `reason`: the first reason why the mirror gave no more, what no later look of the ledger repairs before what passes;
   - `missing`: for `part` which of `comments`, `reviews`, `timeline`, `head` and `flows` GitHub was asked for;
   - `outcome`: `kept`, `renewed`, `superseded` (a build of a newer state was kept meanwhile), `moved`, `failed` or `held`.
3. Its figures are the builds and their requests: all, the ones GitHub counted and the ones answered `304`.
   What is in neither was refused for the rate limit or got no answer.
   They come from the one counter of the hub's requests (`github_calls.Share`), so nothing is counted a second way.
   A read two builds share counts for the build that sent it, and a request with the App's own JWT, which spends another limit, for none.
4. The job `automerge.build_hours` adds them every 10 seconds to `hub.core_pull_build_hour`, at most 100 rows in one statement by the primary key.
   No request of the API runs any of it, and a restart loses at most the last 10 seconds.
5. The `caller` of a build's requests carries the trigger: `job pulls.ready.changed`, in `hub.github_call_hour` the type `hub.pulls.ready.changed`.
   `hub.pulls.ready` and `hub.pulls.read` without a trigger are the requests of these jobs outside a build.
   The twelve names have at most 23 characters, `github_calls.KIND_LENGTH` is 64.
   With about 60 endpoints and answers they are an estimated 1,440 label sets for two credentials, `github_calls.MAX_KEYS` is 5,000.

How to read whether the mirror answers (added on 2026-12-31, #4715): sum the builds and the counted requests of `hub.core_pull_build_hour` over the last 24 hours by `mirror` and `reason`.

- On 2026-12-31, before #4715, none of 14,866 builds in 24 hours was `whole` or `part`, and builds with the reason `gap` sent 44 % of the counted requests.
- With #4715 released, builds with `mirror` `whole` or `part` must appear, and the share of the reason `gap` must fall to the hours in which a delivery of a core repository is really missing.
- A share of `gap` that stays high names an open gap of a core repository or of none, or a webhook that is not compared: `GET /v1/platform/github-mirror` shows which.
- Other reasons, such as `projecting` or `not_reconciled`, may take over part of that share; they have causes of their own.

The count decides nothing: what is built, when and how stays as it was.
It costs one short read more in two cases, both timed in `test_mirrored_timing.py`: why the reader's row was not read (`mirrored.UNSEEN`), and whether a delivery was lost also while the ledger has not reached the newest change (`mirrored.LOST`).

### What the ETag cache drops

Added on 2026-12-27.
A build asks GitHub again with the ETag of the answer its client kept, and GitHub does not count a `304`.
An answer the client's cache dropped is read again without an ETag, as a counted request.

Measured with real answers of GitHub on 2026-12-27:

- The answers of one build of one pull request of dfxswiss/agent are 0.37 MiB on average, over 8 pull requests.
  The largest are the timeline (201 KB), the activity (35 KB), each list of workflow runs (33 KB), the pull request (24 KB) and each list of check runs (18 KB).
- 153 open pull requests thus need about 61 MiB in one client, while its cache keeps at most 32 MiB (`github_app.ETAGS_MAX_BYTES`) and 4,096 answers (`ETAGS_MAX`).
- Of 377 reads of comments and of reviews in production, GitHub counted 171, although these lists rarely change.

So the caches probably drop answers that are read again, but nothing in production showed it.
Each client's cache therefore counts, under the name of the job that owns the client (`agent_hub.pulls.etag_figures`):

1. The answers and bytes it keeps now.
2. The answers it dropped, by the limit that decided: `count` (`ETAGS_MAX`), `bytes` (`ETAGS_MAX_BYTES`) or `answer` (one answer longer than `ETAGS_MAX_ANSWER_BYTES`, which is not kept at all).
3. The misses: the answered requests that carried no ETag because the answer of their address had been dropped, by the reason of that drop.
   The first read of an address is no miss.
   Neither is a read whose answer is never kept because it carries code.

A miss is not always a request lost: where the answer had changed meanwhile, GitHub would have counted the request with an ETag, too.
The misses are also a lower bound, because a cache remembers only the last 16,384 addresses it dropped, about 1.3 MiB.

The counts stand in the memory of the hub process, and the job `storage.textfile` writes them every minute ([08-monitoring.md](../spec/08-monitoring.md)).
No statement and no request of the API runs any of it, and a restart begins at zero.
The limits of the cache and what it drops first stay as they were.
The process's two stores beside the clients (`hubfacts.SETTLED`, `standing.Standing`) send no ETag and are not counted here.

## No build per step of a check

Added on 2027-01-02 (#5917).

Every step of a check run or a commit status of a head is a change of its pull request: the row of the check changes, and the trigger `hub.core_pull_changed_by()` moves `changed_at`.
Each such step made the pull request due, and both jobs built it at once.
A build that soon after a change is never proven whole by the mirror, because the ledger must have looked 65 seconds beyond the newest change (`mirrored.PROVEN_S`), so it asks GitHub.
In production on 2027-01-02 the trigger `changed` caused 19,587 of the 25,687 builds of 24 hours and 123,800 of their 196,810 counted requests, and 6,442 builds with 52,823 requests were proven only in part or not at all because the ledger was behind the change.
The measurement of 2026-12-27 ("What a build cost and why it ran" above) had already shown it: 61 of 234 repeated builds came less than 30 seconds after the one before, and for 86 of them only `changed_at` had moved.

The rule (`agent_hub.automerge.pendingwait`, `hubfacts._waits`): a pull request that is due only for a change is not built before 95 seconds passed since its last build (`pendingwait.WAIT_S`), as long as all of the following holds.

1. The reader's row says that checks of the head are pending, and said so at the last build.
   The end of the last check and the first failed check change that state, so both are built at once, as is a green head whose checks run again.
2. The newest change is a step of a check: a check of the head was written at exactly the time of that change.
   The trigger takes this time from the row of the check, and every other writer of `changed_at` has a time of its own, so an act of a person on the page is built at once although no row of the pull request shows it.
3. Nothing but checks changed since the last build.
   Three witnesses say so, each equal to its value at that build: the reader's row of the pull request without the columns its own trigger leaves out, the mirror's rows of the pull request, its comments, reviews, review threads, draft events and head, and the reader's tip of the base branch.
   So a new head, a review, a comment, a label, a Ready, a return to draft and a push to the base are built at once as before.
4. A check is still to end whose result a later build would read: a check run or a commit status of the head, other than the verdict on the heavy runs and the hub's own statuses.
5. What the flow waits for did not just happen: since the last build neither did the light checks of the head all end, nor did a check, a run or a check suite fail.
   The light checks are known by the names the hub already has (`light.RUNS`, `light.PLATFORM`), without a request.
   In a repository neither list names, every check that ends may be one of them, so each end is built at once there.
6. Nothing waits for the facts now (`hubfacts._AT_ONCE`): no live merge request, no Ready the hub ordered for this head and has not written yet, no act of a person since the last build, and it is not the release pull request.
   Each of these also ends a wait that runs.
7. No build of it was asked for once more, and its last build neither failed nor left a fact unread.

The 95 seconds are no free number: they are `mirrored.PROVEN_S` and one pass of the delivery ledger (`ledger.PASS_SECONDS`), the time after which the ledger can have looked far enough beyond the changes that came up to one pass after the last build.
The later build is then proven whole where no further step came shortly before it.

The hub remembers what the last build stood on in the memory of its process, so there is no new column and no new statement on a request of the API.
The pull request is left out of the due ones only while the reader's newest time of it is the one the wait was judged at: every further change that moves this time makes it due at once and is judged again, by one statement by the key of the pull request and the mirror's rows, without a request to GitHub.
Whatever the hub does not know is built as before: after a restart, for a pull request the mirror does not hold or whose lists it is not sure of, for a base without a known tip, and while the mirror's switches are off.
A pull request that waits is no build and is not counted as one (`buildhours.uncounted`); each job counts (`agent_hub_pull_facts_deferred_total`) and logs how many it left, and the effect shows as fewer builds of the trigger `changed`.

The rule moves only the time of a build.
Which readers of the facts it reaches:

- The merge, the Ready and the order of a review take kept facts only while they were built after the reader's newest change of the pull request (`hubfacts.current`).
  The facts of a pull request that waits are older than that change, so each of the three waits for the build and none is decided on older facts.
- Three paths read the kept facts of exactly the head whatever their age, and did before this rule: the start of the light checks (`prflow/start.py`), the choice of its workflows (`prflow/live.py`) and whether the light checks ran (`coordinator/store.py`, `light_ran`).
  These facts may now be older by up to 95 seconds plus the queue and the build.
- The state of the pull request says meanwhile that its facts are waited for (`hub.core_pull_merge_state()`, `facts_waiting`).

What it costs:

- While the checks of a head run, this rule delays what the page of the pull request shows of the merge conditions by up to 95 seconds plus the queue and the build, for the facts alone.
  Delayed are the outcomes in the tree of the merge conditions, single checks and the state of the light checks as the facts name them, and a waiting reason taken from the facts.
  Immediate as before are the rows of the checks, the CI state and its counts, the class and the decision hold, the mark that the facts are being refreshed, a failed check, the end of all checks, and by points 2, 5 and 6 an ordered Ready, an act of a person and the end of the light checks.
- That delay is an exception to the rule that every event reaches the user in under one second ([KONZEPT E-105](../KONZEPT.md#e-105)), which the owner accepted on 2027-01-02 for this derived state only.
  Its extent: while the checks of a head run, the merge conditions derived from the facts of a merge may be up to `WAIT_S` (95 seconds) older than the newest step of a check.
  The deliberate wait is at most `WAIT_S`; the queue and the build take the time they took before and are no part of the exception.
  Its limits: the rows of the checks, `ci` and `ci_counts` stay immediate, and what can change a decision is built at once (points 1 to 7).
  Not accepted are a longer interval, a wait after the checks have ended and a delay of the rows of the checks themselves; each of them needs a new decision.
  Tests hold these limits: one pins the 95 seconds, one shows that the end of the checks ends a running wait, one that further steps do not extend it, and one that only the build of the facts knows the wait.
- Which running checks the facts leave out (an ignored workflow, a check that is itself a verdict) only a build knows.
  A decision that becomes possible while nothing but such checks still runs is therefore not recognized as one and follows by up to `WAIT_S`, unless a merge is requested or a Ready is ordered.
  The end of a light check counts as such once the hub knows the workflow of its run.
- A change that moves `changed_at` alone and is followed by a step of a check before a job takes the pull request shows as that step.
  An act of a person, an ordered Ready and a move of the base are seen all the same.
- A change whose time is not later than the reader's newest time of the pull request ends no wait that runs: the next step or the end of the wait takes it up.
- Facts are late 120 seconds after the change (`hubfacts.LATE_S`), and after the end of the wait where the hub left the pull request to wait on purpose, as long as no newer change came.
  So the alert does not fire for a wait of this rule, and it fires up to 95 seconds later when the build after one does not come.

Considered and not done:

- Every pull request with clean reviews built at once (the rest of `hubfacts._AWAITED`): these are most of the pull requests whose checks run, so most of the saving would go.
- The step from queued to running no change for the trigger: it needs a migration and is a change of its own.
- A renewal that leaves the time of the last build as it was: a renewal succeeds only where every row of the mirror, the checks included, is that of the last build, so it cannot keep a build away.

## Alternatives

- More builds at once inside the reader's pass: rejected, because the pass sends one request at a time, and a merge would still wait for the end of the reconciliations.
- Build only the pull request of the event: rejected, because a push to the base changes the others as well, and they must become fresh without an event of their own.
- Decide without fresh facts from the hub's rows: rejected, because the rows do not hold every condition, for example the protected paths.
