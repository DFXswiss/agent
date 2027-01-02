# ADR-2930: A review stays valid when the new head only takes the base branch in

Status: Accepted (2026-12-26), on the owner's order of that day.
It amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 1 and [ADR-1298](1298-no-ready-before-review-1-and-review-2.md): a review record the hub carried over to a head counts as a review of that head.
It amends the rule of the [pull request records](../pull-request-records.md) that a record counts only for exactly its head.
It amends [ADR-1193](1193-reduced-review-of-merge-only-and-markdown-only-heads.md) for every pull request whose reviews are records: such a head needs no review of its own.
Amended on 2026-12-27: a conflict in any CSV file keeps the reviews, not only one in the two lists (section "Amendment of 2026-12-27: every CSV file"); points 2 to 4 are to be read with it.
[ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md) stood beside it for the working mode `coordinator`; since 2026-12-31 the record of this decision takes its place there while the records decide, beside the visual baseline carry of [ADR-1525](1525-visual-review-of-screenshot-baselines-keeps-the-code-reviews.md).
Amended by [ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md) (2026-12-27): a CSV file is no change, whatever its rows say and also in a commit of the branch's own, and a conflict in a Markdown file keeps the reviews.
It replaces point 4 and points 19 to 21 and ends the judgement by rows; points 1, 3, 5 and 23 are to be read with it.
Amended by [ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md) (2026-12-27): an entry of a list that the pull request and the base branch both removed is no change of the pull request.
Its point 23 is amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): the rows of the heavy runs and the repair of a red run come after a clean Review 1 as well; the rows keep the reviews since ADR-3588, the repair does not.
Amended by [ADR-4405](4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md) (2026-12-29): outside the core repositories a head only a session's read named is compared once the hub's own read or a registration names it, however late that registration arrives.
Amended on 2026-12-29: the hub carries no review to a head that changes no file against its base, because nothing of what was reviewed is left; the comparison names `own_change`.
Amended on 2027-01-02, on the owner's order of that day: every clean merge of the base branch keeps the reviews, and where the comparison cannot prove one, that is a defect of the hub ([amendment](#amendment-of-2027-01-02-every-clean-merge-keeps-the-reviews)).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: In every repository, Review 1 and Review 2 stay valid at a new head that only takes the base branch in and leaves the pull request's own change as it was reviewed.
  The hub proves that by a comparison outside every request, keeps the proof and carries the review record over.
  Every other new head voids the reviews as before, but for the CSV and Markdown files of ADR-3588, and the light checks have to pass at every new head.
  A measurement or test run of the branch still counts after the branch took the base branch in.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Every merge into a base branch puts other open pull requests into conflict, mostly in lists several of them add to, such as the two lists of test runs and response times.
- They take the base branch in and get a new head, and a review counted only for exactly the head it names.
  So a clean pull request needed both reviews again although nothing of its own had changed.
- A take-in also made the check of the response times red: in a conflict the newer row of `develop` stays, and the check then named the endpoint as not measured by the branch.
  A new measurement is a commit of the pull request's own, which voids the reviews again.

## Decision

### When a review stays valid

1. A review record of an earlier head stays valid at the current head when all three points hold:
   - The current head descends from the reviewed head, and every commit after the reviewed head on the branch's first-parent line is a merge with two parents whose second parent is a commit of the pull request's base branch.
     The hub's own merge of a conflict is such a commit.
   - The pull request changes the same files as at the reviewed head.
   - The change of each file against its merge base with the base branch is the same at both heads.
     With several merges each one is judged by itself, against its own two parents and their merge base (ADR-3588), so the last two points hold between the first parent of each merge and the merge.
2. The change of a file is the same when its patch is the same: every line, added, removed or around the change, in the same order.
   Only the line numbers may differ, and where the base branch changed the file as well, the unchanged and removed lines of each hunk have to stand exactly once in the file at the old and at the new merge base.
   The base branch has to have left the lines around them alone, on each side up to a line that stands only once in both texts or to the end of the file.
   Every shortest line diff between the file at the two merge bases has to leave these lines where they are, so no other reading of what the base branch did puts the change elsewhere.
   Where the place is not certain, or the base branch removed and added more than 500 lines of the file, the built comparison proves nothing and carries no review; for a clean merge that is a defect (amendment of 2027-01-02).
   Otherwise a merge could put the same lines beside another place that looks the same, also where the base branch changed the reviewed place and an equal one was left over or came new elsewhere.
   A file for which GitHub gives no patch, such as an image or a renamed file, is the same when its content is the same at both heads and at both merge bases.
   A patch that does not hold every added and removed line GitHub counts for the file is read as none.
   Where the base branch changed the file as well, the patch also has to give exactly the file of each head when it is applied to the file at that head's merge base, by the blob ID of the result; so a patch cut inside a line proves nothing, and the whole texts decide.
   GitHub answers a renamed image whose content changed like one whose content did not, so a missing patch never counts as an unchanged file.
   The mode of every file has to be the same at both heads and at both merge bases as well, because no patch names it.
   What is no regular file, such as a symbolic link, is the same only when its content is, also under the path of a list.
3. A conflict resolution therefore voids the review, because it changes the patch.
   So does an edit of the base branch within the three lines around a change, unless the file is the automatic merge of both sides (point 19).
4. The exceptions are CSV files and the Markdown files that were in conflict ([ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).
5. An own commit that changes another file than CSV and a merge of another branch void the review.
   The built comparison also carries nothing where the hub cannot tell: more than 20 commits, 300 files or more, a file whose content GitHub does not give, or a repeated refusal of GitHub; for a clean merge each of these is a defect (amendment of 2027-01-02).
6. This holds for Review 1 and Review 2, and only for a review record without an open merge blocker.
   While the newest record of either run names a merge blocker, neither run is carried, whichever was recorded first: taking the base branch in never clears a blocker.
   So a run is carried again only once the other one was repeated without a blocker.
   It holds for every open pull request of every repository whose reviews are records: the listed, coordinated core repositories and every repository the organization does not list.
   No repository needs a file, an entry in a list or a switch for it, and a repository added later has it at once.
   The base branch is the working branch of the repository, the one its pull requests go to: `develop` or, without one, the default branch of a core repository, and the default branch of any other.
   What stands on it went through its own reviews.
   A review of a pull request into another branch is never carried, and a comparison is not kept when the pull request of a core repository changed its target meanwhile.
   Otherwise a pull request could target a side branch for a moment, take unreviewed commits in from it and keep its reviews when it targets the working branch again.
   A pull request that ever changed its base branch, by a person or by GitHub, or whose base branch was rewritten under its name by a forced push or a deletion, keeps no review at a new head either (`retargeted`).
   Commits a rewrite dropped from the base count as the pull request's own change from then on, and no review read them there.
   A review given while it went into a side branch read only the change against that branch, and once it goes into the working branch the side branch's commits would count as reviewed.
   GitHub's own history of the pull request tells it, as the last read of the comparison, so a change of the base while the heads are compared is seen as well.
   A release pull request, one from `develop` or `staging`, is never carried either.

### How the hub carries it

7. The hub's reader compares the heads, not a request and not a device (`agent_hub.pulls.review_carry`): a pass every two seconds finds the open heads whose newest review of a run names another head, by an index, and reads the commits and the two changes from GitHub.
   Outside the core repositories it takes the pull requests whose head a session named within the last day, and reads the pull request itself first, because the hub keeps no base branch of it.
   That comparison is no part of the switch `pull_records_outside_hub`, which stays the switch of the hub's own Ready and merge there.
8. Every comparison is kept once per head and run in `hub.pull_record_comparison`, with the reviewed head, both merge bases and either the proof (`patch` or `lists`) or the reason why the review lapsed.
9. A proven one adds a record of the kind `carried_review` at the new head to `hub.pull_record`.
   It names the review it came from, the reviewed head and the proof, and has no findings of its own.
   To-dos and hints stay with the review itself, so nothing is counted twice.
10. A later head is always compared with the head that was reviewed, never with one a review was carried to, so small differences cannot add up.
11. A review of the head itself goes before a carried one, whatever its result.
12. The merge decision (`github.merge` and auto-merge), Ready, the answer to a device, the start of the light checks and the coordinator count a carried record as the review of that run at that head.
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

## Amendment of 2026-12-27: every CSV file

18. When a merge of the base branch conflicts in nothing but Markdown and CSV files, Review 1 of the head before the merge stays valid after the conflict is resolved and is never repeated.
    The same holds for a clean Review 2.
    Only the checks of the new head have to be green.
19. It is proved, never assumed.
    The new head has to be a merge of the reviewed head and the base branch, or a line of such merges (point 1).
    Every file that is no CSV file is the same change as in point 2, or its content is exactly the automatic merge of the reviewed file and the base branch's.
    A conflict has no automatic merge, so a resolution by hand is another change, and so is one line added to a clean merge.
    For CSV and Markdown files ADR-3588 says what holds.
20. A CSV file is every file whose name ends with `.csv`, in every repository and under every path; no list of paths names them.
    Until [ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md) it was judged by its rows; since then its rows decide nothing.
21. The kinds the platform merges by itself stand in `agent_runner.github.merge_lists.FORMS` alone ([ADR-3037](3037-the-platform-merges-the-generated-lists-by-their-rows.md)).
22. No place asks for a new Review 1 of such a head: Ready, the start of the checks, the coordinator's review jobs, the merge conditions, `agent/approval` and the page of the pull request all read the carried record.
    A test per place fails when one still does.
    The instruction "fix merge conflicts" says the same ([ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md) section 9).
23. After a clean Review 1 a session pushes nothing but a conflict resolution, the rows of the heavy runs, or the repair of a red run or a defect ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).
    The rows alone need no new review ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 6).
24. The rule is defined in `docs/a38.md` (section "Review records") alone, for every repository; another repository only refers to it.

What the comparison does not cover yet, a defect since the amendment of 2027-01-02: a file both sides changed with only blank or repeated lines between the two changes, and any file over 5 MiB whose text the comparison needs.
A text file between 1 MB and 5 MiB is compared like a smaller one: GitHub's answer for its path holds no text, so the hub reads its blob and takes it only in its full size.
Before that was added, 20 of the 268 heads compared on 2026-12-27 lost their reviews as `too_large`; the ones a clone could still show all changed `docs/platform/spec/03-api.md` (1.2 MB).
The harm accepted with it: where code reads a CSV file as its data or configuration, a head can change its rows without a review; the checks at the new head are what covers it.

## Amendment of 2027-01-02: every clean merge keeps the reviews

The owner's rule of 2027-01-02:

25. A review judges what the pull request changes.
    A new commit on the base branch never invalidates Review 1 or Review 2 of a feature branch.
26. A head that took the base branch in without a change made by hand keeps both reviews, also when the merge touches files the pull request changes, and the hub carries their records over without a new review.
27. Only the author's own new content needs a review: a new commit of the branch's own, or a conflict resolved by hand, and of a conflict only the resolved hunks ([ADR-3099](3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md)).
    The exceptions for CSV files and for Markdown conflicts ([ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)) stay, and so does an open merge blocker (point 6), which was never a clean review.
28. At the new head the light checks have to be green, and the rows of the heavy runs are owed as their rules say.
29. The comparison of points 1 to 3 and 19 is how the hub tells a clean merge from one with a change made by hand.
    It may not ask for more than that: where it carries nothing over to a clean merge, that is a priority 1 defect of the hub, repaired in the comparison and never answered by a new rule that asks for the review.
    The limits of points 2 and 5, the several merge bases of ADR-3588 point 9 and a review given after a change of the base that is not carried (point 6, `retargeted`) are such defects.
    A review given before the pull request moved to the working branch read another change, so it is not carried; that is no effect of a new commit on `develop`.
30. Until a defect is repaired the hub carries no record it cannot prove, because a change made by hand in a merge commit must not pass as a clean merge.
    The head then still gets a review, and the defect is reported.
31. This amendment is for reviews that are records, because only a record can be carried over.
    Where a review is a comment, the guard judges a later head as before ([ADR-1193](1193-reduced-review-of-merge-only-and-markdown-only-heads.md)): a clean merge gets one reduced Review 1, and a Review 2 of its own where the merge waits for Review 2.

## Alternatives not taken

- Comparing the trees or the patch of the whole pull request in one piece: every list both sides added to would void the review, which is the case that started this.
- Accepting a conflict resolution in code when both sides seem to be kept: no comparison of text can tell that the combined code is right.
- A reduced review of the merge (ADR-1193) for a head the comparison proved unchanged: it is one more review run for a change nobody made.
  A head whose conflict resolution voids the reviews gets the reduced review of [ADR-3099](3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md), or both full reviews where that decision asks for them.
- Letting the light checks of the reviewed head count as well: the merged code is new, and only a run at the new head tests it.
- A rule per repository, by a file, a list or a switch: a repository without its entry would keep the old rule, and nobody would notice.
- Reading the modes and contents from GitHub's tree of a commit: the tree of a large repository is cut, and a cut answer proves nothing.

## Consequences

- A reviewer never sees the combination of the pull request with what the base branch brought.
  The light checks at the new head and the heavy test runs of the release cover it.
- Five kinds of pull request are not covered.
  One into another branch than the working branch is reviewed again at every new head.
  So is one that ever changed its base branch, such as a stacked one, or whose base branch was rewritten, also when its review is newer than the change: no stored time proves which base a review read.
  For such a newer review that is the built state and a defect of the hub, no rule (point 29).
  One of a repository the organization lists for the overview only keeps its review comments, so there is no record to carry; the reduced review of ADR-1193 stays there.
  One of a repository the hub's GitHub App is not installed for cannot be compared, and its review lapses as before.
  One outside the core repositories whose head no session named within the last day, for example a head pushed past the platform, is reviewed again.
- Outside the core repositories the hub marks Ready and merges by itself only with the switch `pull_records_outside_hub`.
  Without it a person does both, and the page of the pull request and the answers to a device show the carried reviews.
- A comparison costs at most two reads per commit after the reviewed head and one of the history of the base branch; outside the core repositories one of the pull request more.
  The two reads of a commit are its parents and, for a merge, whether the merged commit is on the base branch, or else the files it changed.
  Each merge costs three more, of the changes of its two sides and of whether they have one merge base alone, and one per 50 files, and each commit of only CSV files one for its comparison with its parent and one per 50 files for their modes (ADR-3588).
  Each file whose mode, content and patch alone do not prove the same change costs up to six more for its texts, twice as many where it is over 1 MB; no text of a CSV file is read.
  Each Markdown file the base branch no longer has costs one more, the changes of the base branch, and a head without a merge one for its merge base.
  A merge with a conflict in a Markdown file costs one more per 50 places a `.gitattributes` may lie in, and one per text of such a file.
- The commands for the same comparison by hand are `python3 scripts/review_carry_proof.py --help`; the script loads the hub's own comparison.
  A clone does not hold the history of the base branch, so the script cannot name `retargeted`: look at the page of the pull request for it.
