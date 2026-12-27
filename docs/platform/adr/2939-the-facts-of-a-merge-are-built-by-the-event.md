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
   - The facts of a reviewed pull request are renewed three minutes before they are too old to decide on, unless the budget is low.
   - A refused or deferred Ready asks for nothing: a blocked approval never causes a read ([E-93](../KONZEPT.md#e-93), points 3 and 4).
   - After such a build the hub decides, writes the Ready and merges by itself; the session need not ask again.
8. While a pull request has no fresh facts, its waiting reason names the condition the hub's own row shows as missing: `not_admin`, `draft`, `review1`, `review2`, `checks` or `not_mergeable`.
   `not_read_yet` stays for a pull request whose row shows none.

## Consequences

- No condition of a merge changes: the same rules decide on the same facts, only earlier.
- A build sends at most a few reads more: a remembered read it no longer needs, and up to three more looks at a pull request whose merge state GitHub still computes.
- More builds run in the same time, all within the one guard: below 1,000 remaining points the job builds one at a time, below 200 none.
  The job looks at the points before it takes each pull request.
- Amended on 2026-12-27: the job begins no pass while less than half of one of the installation's two quotas, REST (`core`) or GraphQL (`graphql`), is left (`agent_hub.pulls.ready.RESERVE`).
  The installation's quota is also the one the sessions' operations spend, and the job had no bound above 1,000 points.
  On 2026-12-26 from 23:00 to 23:17 UTC it sent 4,681 counted requests of the 7,850 of the hour, and since its release at 19:28 UTC the quota was spent before the end of every hour.
  Below the reserve the reader builds these pull requests in its pass, as before this decision.
- Amended on 2026-12-27 (#3107): a build no longer asks what another build already knows ("Requests of a build" below).
- Amended on 2026-12-27: the hub counts every build by its trigger and by what the mirror proved ("What a build cost and why it ran" below).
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
     A lost delivery is an open gap of the ledger, a gap closed without its delivery (`settled`, `expired`, `import`), or anything GitHub sent before the ledger's first walk or during a pause of more than three days (`gh_hook_health.unlisted_until`).
     Two refusals of the webhook route are no such loss, as the next two points say;
   - a delivery refused for its owner (`403`, `owner`) counts for the repository its gap names, and for no other.
     A listed repository of a further installation ([ADR-2842](2842-the-hub-acts-through-further-installations-of-its-app.md)) and a transferred one are refused too, so a gap that names the repository always counts.
     A gap from before the ledger kept the repository names none.
     It is no loss when every hook the webhook route held at its time was an `owner` hook of the repository's owner, because the route then refuses only other owners.
     While the hub held no such hook, or also one of another owner or of an App, it counts for every repository (`mirrored._doubtful`).
     Before this rule the refused deliveries of the App's other installations left every pull request opened before 2026-12-27 12:35 UTC without a proof;
   - a push refused for its size (`413`, `size`) counts only until a reconciliation of the reader that began at least 65 seconds after it is complete.
     No fact of this list comes from a push: a new head of a pull request has a delivery of its own.
     The reconciliation reads the listed branches at GitHub, and a tip the newest delivered push does not name is not proven (point 4).
     Every other event refused for its size counts for good;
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

## Alternatives

- More builds at once inside the reader's pass: rejected, because the pass sends one request at a time, and a merge would still wait for the end of the reconciliations.
- Build only the pull request of the event: rejected, because a push to the base changes the others as well, and they must become fresh without an event of their own.
- Decide without fresh facts from the hub's rows: rejected, because the rows do not hold every condition, for example the protected paths.
