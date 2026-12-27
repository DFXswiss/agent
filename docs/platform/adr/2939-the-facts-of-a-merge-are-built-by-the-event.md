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
3. Up to four builds run at once, each on answers it asked for beside each other: the hub remembers which reads the newest build of the repository needed and sends the same ones for the next build together.
   A build checks and decides as before; a remembered read that is missing or fails only costs time.
4. The job reads with a client of its own under the reader's rate guard: one budget, one hold.
5. Two builds of one pull request may overlap, and the facts of the older state never replace the newer ones.
6. Each build is decided right after it was kept, and the jobs that write the Ready and the merge begin at once (`agent_hub.jobs.wake`).
   Their intervals stay as the net for a lost event.
7. The job builds facts that stay missing or expire without a new event again by itself, because no event would do it.
   DFXswiss/agent#2924 had a clean Review 1, green checks and no conflict on 2026-12-26, and its Ready was refused `facts_unavailable` five times in six minutes.
   - A build that failed, and one that could not read who holds the draft, is built again at once, then after 4, 15 and 60 seconds, and no more until the pull request changes.
     Before, a failed build waited 60 seconds and an unread hold up to five minutes.
   - The facts of a reviewed pull request are renewed three minutes before they are too old to decide on, also while the budget is low (amended on 2026-12-27, #3336).
   - Facts built over a read that failed for a moment (`timeout`, `unreachable`, `unavailable`) are built again at the same times (#3336).
     Such a read leaves a failing value, for example `checks` `failure` or no merge method, and it stood until the facts aged.
   - A refused or deferred Ready asks for nothing: a blocked approval never causes a read ([E-93](../KONZEPT.md#e-93), points 3 and 4).
   - After such a build the hub decides, writes the Ready and merges by itself; the session need not ask again.
8. While a pull request has no fresh facts, its waiting reason names the condition the hub's own row shows as missing: `not_admin`, `draft`, `review1`, `review2`, `checks` or `not_mergeable`.
   `not_read_yet` stays for a pull request whose row shows none.

## Consequences

- No condition of a merge changes: the same rules decide on the same facts, only earlier.
- A build sends at most a few reads more: a remembered read it no longer needs, and up to three more looks at a pull request whose merge state GitHub still computes.
- More builds run in the same time, all within the one guard: below 1,000 remaining points the job builds one at a time, below 200 none.
  The job looks at the points before it takes each pull request.
- Amended on 2026-12-27: the job builds less while less than half of one of the installation's two quotas, REST (`core`) or GraphQL (`graphql`), is left (`agent_hub.pulls.ready.RESERVE`).
  The installation's quota is also the one the sessions' operations spend, and the job had no bound above 1,000 points.
  On 2026-12-26 from 23:00 to 23:17 UTC it sent 4,681 counted requests of the 7,850 of the hour, and since its release at 19:28 UTC the quota was spent before the end of every hour.
  Below the reserve the job first built nothing and left these pull requests to the reader.
  Amended on 2026-12-27 (#3336): below the reserve, and below 1,000 points, it builds only a pull request whose merge or Ready waits for nothing but the facts.
  That is one of a live merge request, or one with the clean reviews its base needs, no failed check and no conflict (`hubfacts._AWAITED`).
  Only the pause below 200 points stops it.
  The reader builds one at a time, the changes first, and renews nothing below 1,000 points.
  So from 13:38 to 14:07 UTC on 2026-12-27 the finished DFXswiss/packages#423, #419 and DFXswiss/app#2476 had no fresh facts, every decision on them was `unknown`, and a person merged them.
- Amended on 2026-12-27 (#3107): a build no longer asks what another build already knows ("Requests of a build" below).
  `core` itself is two separate budgets, split by endpoint family, each with its own window ([ADR-1914](1914-every-github-quota-wait-is-a-defect.md)); the tightest live window of each resource decides (`RateGuard.left_below`), as a share of its own limit.
  Until #3241 the guard kept one reading for everything, the one that resets last, so the reserve did not engage in production.
  On 2026-12-27 from 10:01 to 10:05 UTC `core` budget 1 fell from 3,551 to 2,820 of 7,850, below the reserve, while the guard held the fresh budget 2 (reset 11:00:57).
  The job went on with about 135 counted requests a minute, 70 of them in budget 1.
  In the hour from 09:00 UTC the hub alone spent 6,970 of budget 2 (`pulls.ready` 4,895, `pulls.read` 2,075) and 4,506 of budget 1.
- No endpoint of the API waits for any of this; it all runs in jobs.
- A restart loses the names and the remembered reads: the first build of each repository after it is as slow as before.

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
4. A file or directory of a branch is asked once per tip of the branch.
   A tip is proven when the newest delivered push and the reader's own read name the same commit, the reader's last reconciliation is at most 120 seconds old and the hub merges nothing into the branch right now.
   Without a proven tip, and for the migrations of a base, GitHub is asked as before.
5. The webhook mirror answers the pull request's comments, reviews and draft events, the checks of its head and of GitHub's merge commit, and whether the head moved during the build (`agent_hub.automerge.mirrored`).
   The push that set the head is asked at GitHub once per head and then kept.
   The mirror answers only while all of this holds; else the build asks GitHub, as before:
   - no rebuild of the mirror runs, and every delivery stored before the build is projected (the build waits at most 2 seconds for it);
   - the delivery ledger compared every webhook with GitHub's own list, and none of the events that carry these facts is missing;
   - the reader read the repository without an error at most 120 seconds ago, and its row and the mirror's name the same state, draft, head, base and checks;
   - comments, reviews, draft events, the workflow runs of the head and the checks of the merge commit: the mirror holds the delivery that opened the pull request, and no delivery of the repository with such a fact was lost since.
     A lost delivery is an open gap of the ledger, a gap closed without its delivery (`settled`, `expired`, `import`), or anything GitHub sent before the ledger's first walk or during a pause of more than three days (`gh_hook_health.unlisted_until`);
   - the same facts: the ledger also compared every webhook at least 65 seconds beyond the newest change of the pull request.
     The reader reads none of them, so nothing else shows that one was lost, and a build right after a change asks GitHub for them;
   - the workflow runs of the head and the checks of the merge commit: the ledger also looked that far beyond the newest check, status or workflow run of the commit.
     The reader's state and counts of a head leave workflow runs out, and a run that ends `startup_failure` has no check run at all, so its loss would leave a red head green;
   - a commit without a check, the head or the merge commit: the mirror stores nothing of it, no check run, no status, not even one that does not count (`agent/light-checks`), and no workflow run.
     A commit with a workflow run alone, for example one that ended `startup_failure`, waits as `action_required` or is still queued, is asked at GitHub, and the arrival of that run changes what a kept build is compared with;
   - whatever the head lacks, an empty list or the entry `agent/light-checks`: proven as its workflow runs are.
     The reader is no witness of it, because the hub fills the row of a head just pushed from deliveries as well;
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
   A whole build runs at least once an hour all the same, and once after a restart.
   A merge of the hub leaves the base's tip unproven until its push shows, so the next migration is always judged on the base after the merge.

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

One push to a base with 20 reviewed open pull requests, all of them built, together:

| Builds of all 20 | Before | Now |
|---|---|---|
| After the push | 307 / 102 | 26 / 23 |
| Once more after the base's tip settled | 285 / 0 | 21 / 0 |
| After the reader's re-read | 285 / 0 | 0 / 0 |
| Total | 877 / 102 | 47 / 23 |

The 23 counted requests are one `GET /repos/{r}/pulls/{n}` per pull request and 3 for the base.

## Alternatives

- More builds at once inside the reader's pass: rejected, because the pass sends one request at a time, and a merge would still wait for the end of the reconciliations.
- Build only the pull request of the event: rejected, because a push to the base changes the others as well, and they must become fresh without an event of their own.
- Decide without fresh facts from the hub's rows: rejected, because the rows do not hold every condition, for example the protected paths.
