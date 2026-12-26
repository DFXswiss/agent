# ADR-2930: A review stays valid when the new head only takes develop in

Status: Accepted (2026-12-26), on the owner's order of that day.
It amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 1 and [ADR-1298](1298-no-ready-before-review-1-and-review-2.md): a review record the hub carried over to a head counts as a review of that head.
It amends the rule of the [pull request records](../pull-request-records.md) that a record counts only for exactly its head.
It amends [ADR-1193](1193-reduced-review-of-merge-only-and-markdown-only-heads.md) for the repositories whose reviews are records: such a head needs no review of its own.
[ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md) stays beside it for the working mode `coordinator`; a head this decision carried needs that carry no more.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: Review 1 and Review 2 stay valid at a new head that only takes `develop` in and leaves the pull request's own change as it was reviewed.
  The hub proves that by a comparison outside every request, keeps the proof and carries the review record over.
  Every other new head voids the reviews as before, and the light checks have to pass at every new head.
  A measurement or test run of the branch still counts after the branch took `develop` in.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Every merge into `develop` puts other open pull requests into conflict, mostly in lists several of them add to, such as the two lists of test runs and response times.
- They take `develop` in and get a new head, and a review counted only for exactly the head it names.
  So a clean pull request needed both reviews again although nothing of its own had changed.
- A take-in also made the check of the response times red: in a conflict the newer row of `develop` stays, and the check then named the endpoint as not measured by the branch.
  A new measurement is a commit of the pull request's own, which voids the reviews again.

## Decision

### When a review stays valid

1. A review record of an earlier head stays valid at the current head when all three points hold:
   - The current head descends from the reviewed head, and every commit after the reviewed head on the branch's first-parent line is a merge with two parents whose second parent is a commit of `develop`.
     The hub's own merge of a conflict is such a commit.
   - The pull request changes the same files as at the reviewed head.
   - The change of each file against its merge base with `develop` is the same at both heads.
2. The change of a file is the same when its patch is the same: every line, added, removed or around the change, in the same order.
   Only the line numbers may differ.
   A file for which GitHub gives no patch, such as an image, is the same when its content is the same at both heads and at both merge bases.
3. A conflict resolution in a code file therefore voids the review, because it changes the patch.
   So does an edit of `develop` within the three lines around a change.
4. A list is the same when it holds both sides, although its patch differs:
   - One of the two lists of test runs and response times (`agent_hub.pulls.lists`) is the same when each of its rows is the row the two sides give: the row of the side that changed it, or the newer one when both did.
     A row of neither side, a lost row, an older row in place of a newer one or another header is a difference.
   - A Markdown file is the same when the pull request adds and removes the same lines in the same order and each block of them keeps at least one of its two neighbours.
     An entry of `develop` beside an entry of the pull request changes nothing then.
5. Anything else voids the review, and so does everything the hub cannot tell: an own commit, a merge of another branch, more than 20 merges, 300 files or more, a file whose content GitHub does not give, or a repeated refusal of GitHub.
6. This holds for Review 1 and Review 2, for every open pull request into `develop` of a listed, coordinated core repository, and only for a review record without an open merge blocker.
   A release pull request is never carried.

### How the hub carries it

7. The hub's reader compares the heads, not a request and not a device (`agent_hub.pulls.review_carry`): a pass every two seconds finds the open heads whose newest review of a run names another head, by an index, and reads the commits and the two changes from GitHub.
8. Every comparison is kept once per head and run in `hub.pull_record_comparison`, with the reviewed head, both merge bases and either the proof (`patch` or `lists`) or the reason why the review lapsed.
9. A proven one adds a record of the kind `carried_review` at the new head to `hub.pull_record`.
   It names the review it came from, the reviewed head and the proof, and has no findings of its own.
   To-dos and hints stay with the review itself, so nothing is counted twice.
10. A later head is always compared with the head that was reviewed, never with one a review was carried to, so small differences cannot add up.
11. A review of the head itself goes before a carried one, whatever its result.
12. The merge decision, Ready, the start of the light checks and the coordinator count a carried record as the review of that run at that head.
    The light checks have to run and pass at the new head as at every other one.
13. The coordinator orders no review of a head while the comparison is due, for at most the time its machine names (`CARRY_WAIT`).
14. The Agent API shows a carried review with its origin (`review.carried`) and the comparison of the head (`review_carry`), and the page of the pull request says which head was reviewed and why the review counts or lapsed.
    No request reads GitHub for it.

### The two lists after a take-in

15. A row counts as renewed when a commit of the branch entered it and the row of the current head is at least as new.
    A take-in that keeps a newer row of `develop` therefore asks for no new measurement and no new test run.
    `scripts/due_tests.py` does so since [ADR-2663](2663-one-row-per-heavy-test-run.md), and `scripts/response_times_touched.py` does so from now on.
16. An older row in place of the one the branch entered does not count, and neither does a row the branch only copied from `develop`.
17. The limit: when both sides changed the code of one endpoint, the combined code is measured by the 72-hour rule of the release, not by the pull request.
    The same holds for a test run.

## Alternatives not taken

- Comparing the trees or the patch of the whole pull request in one piece: every list both sides added to would void the review, which is the case that started this.
- Accepting a conflict resolution in code when both sides seem to be kept: no comparison of text can tell that the combined code is right.
- A reduced review of the merge (ADR-1193) for these repositories: it is one more review run for a change nobody made.
- Letting the light checks of the reviewed head count as well: the merged code is new, and only a run at the new head tests it.

## Consequences

- A reviewer never sees the combination of the pull request with what `develop` brought.
  The light checks at the new head and the heavy test runs of the release cover it.
- A comparison costs at most one read per merge commit, one per merged commit of `develop`, two of the changes, and four per list or file without a patch.
- The commands for the same comparison by hand are `python3 scripts/review_carry_proof.py --help`; the script loads the hub's own comparison.
