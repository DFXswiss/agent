# ADR-2930: A review stays valid when the new head only takes the base branch in

Status: Accepted (2026-12-26), on the owner's order of that day.
It amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 1 and [ADR-1298](1298-no-ready-before-review-1-and-review-2.md): a review record the hub carried over to a head counts as a review of that head.
It amends the rule of the [pull request records](../pull-request-records.md) that a record counts only for exactly its head.
It amends [ADR-1193](1193-reduced-review-of-merge-only-and-markdown-only-heads.md) for every pull request whose reviews are records: such a head needs no review of its own.
Amended on 2026-12-27: a conflict in any CSV file keeps the reviews, not only one in the two lists (section "Amendment of 2026-12-27: every CSV file"); points 2 to 4 are to be read with it.
[ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md) stays beside it for the working mode `coordinator`; a head this decision carried needs that carry no more.
Amended by [ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md) (2026-12-27): an entry of a list that the pull request and the base branch both removed is no change of the pull request.
Its point 23 is amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): the rows of the heavy runs and the repair of a red run come after a clean Review 1 as well; the rows keep the reviews, because a CSV file is no change, and the repair does not.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: In every repository, Review 1 and Review 2 stay valid at a new head that only takes the base branch in and leaves the pull request's own change as it was reviewed.
  The hub proves that by a comparison outside every request, keeps the proof and carries the review record over.
  Every other new head voids the reviews as before, and the light checks have to pass at every new head.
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
2. The change of a file is the same when its patch is the same: every line, added, removed or around the change, in the same order.
   Only the line numbers may differ, and where the base branch changed the file as well, the unchanged and removed lines of each hunk have to stand exactly once in the file at the old and at the new merge base.
   The base branch has to have left the lines around them alone, on each side up to a line that stands only once in both texts or to the end of the file.
   Every shortest line diff between the file at the two merge bases has to leave these lines where they are, so no other reading of what the base branch did puts the change elsewhere.
   Where the place is not certain, or the base branch removed and added more than 500 lines of the file, the head gets a new review.
   Otherwise a merge could put the same lines beside another place that looks the same, also where the base branch changed the reviewed place and an equal one was left over or came new elsewhere.
   A file for which GitHub gives no patch, such as an image or a renamed file, is the same when its content is the same at both heads and at both merge bases.
   A patch that does not hold every added and removed line GitHub counts for the file is read as none.
   Where the base branch changed the file as well, the patch also has to give exactly the file of each head when it is applied to the file at that head's merge base, by the blob ID of the result; so a patch cut inside a line proves nothing, and the whole texts decide.
   GitHub answers a renamed image whose content changed like one whose content did not, so a missing patch never counts as an unchanged file.
   The mode of every file has to be the same at both heads and at both merge bases as well, because no patch names it.
   What is no regular file, such as a symbolic link, is the same only when its content is, also under the path of a list.
3. A conflict resolution therefore voids the review, because it changes the patch.
   So does an edit of the base branch within the three lines around a change.
4. One kind of generated file is the exception: the two lists of test runs and response times (`agent_hub.pulls.lists`), under the same paths in every repository.
   Such a list is the same when each of its rows is the row the two sides give: the row of the side that changed it, or the newer one when both did.
   A row of neither side, a lost row, an older row in place of a newer one or another header is a difference.
   A conflict in any other file, a Markdown file included, voids the review.
5. Anything else voids the review, and so does everything the hub cannot tell: an own commit, a merge of another branch, more than 20 merges, 300 files or more, a file whose content GitHub does not give, or a repeated refusal of GitHub.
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

18. When a merge of the base branch conflicts in nothing but CSV files, Review 1 of the head before the merge stays valid after the conflict is resolved and is never repeated.
    The same holds for a clean Review 2.
    Only the checks of the new head have to be green.
19. It is proved, never assumed.
    The new head has to be a merge of the reviewed head and the base branch, or a line of such merges (point 1).
    Every file that is no CSV file is the same change as in point 2, or its content is exactly the automatic merge of the reviewed file and the base branch's.
    A conflict has no automatic merge, so a resolution by hand is another change, and so is one line added to a clean merge.
20. A CSV file is every file whose name ends with `.csv`, in every repository and under every path; no list of paths names them.
    It is judged by its rows (`agent_hub.pulls.own_change.rows_kept`).
    A row the pull request did not change is that of the base branch, and one only the pull request changed is its own.
    Of a row both sides changed, a list whose kind a script resolves holds what the script makes of it.
    Two counts of requests of one time are the exception: the script asks the list of measurements beside them, so the row of either side stands there.
    In every other CSV file the row of either side stands there.
    A lost row, a row of neither side, or a changed first row is another change.
21. The kinds the platform merges by itself stand in `agent_runner.github.merge_lists.FORMS` alone ([ADR-3037](3037-the-platform-merges-the-generated-lists-by-their-rows.md)); a test holds the hub's rule to what that merge writes.
22. No place asks for a new Review 1 of such a head: Ready, the start of the checks, the coordinator's review jobs, the merge conditions, `agent/approval` and the page of the pull request all read the carried record.
    A test per place fails when one still does.
    The instruction "fix merge conflicts" says the same ([ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md) section 9).
23. After a clean Review 1 a session pushes nothing but a conflict resolution, the rows of the heavy runs, or the repair of a red run or a defect ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).
    The rows alone need no new review ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 6).
24. The rule is defined in `docs/a38.md` (section "Review records") alone, for every repository; another repository only refers to it.

What stays uncovered: a CSV file both sides added under the same path, one that was renamed or got another mode, and any file over 5 MiB whose text the comparison needs get a new review.
Some correct resolutions the hub cannot prove get one as well:
- a list of measurements in which only one side changed a row and set it back, or a list of requests whose script takes a count out: the hub expects the row of that side, or the count;
- a list of runs in which only one side entered a run that did not fail and has a time in the future: Git keeps that row, but the hub expects the real run of the other side, as the script does;
- a CSV file whose rows cannot be told apart, because one stands there twice: it keeps the reviews only when every changed row of both sides is there, and where both changed how often one row stands, either count may stand;
- a CSV file, except a list of results, in which both sides took the same row out and put different ones in;
- a CSV file, except a list of results, in which both sides added a row of the same name with other values: these may be one row or two;
- a list of results in which both sides changed a row, be it only its `ignored_until`, and one of the two times has another form than its script writes: UTC with a `T` and a `Z`, whole seconds for a run and also milliseconds for a measurement; the same holds for a duration of a measurement that is no number;
- a CSV file whose first row one side changed, added or moved: nobody can tell a header from a row; only a list of runs or measurements may get or lose its column `ignored_until`;
- a file both sides changed with only blank or repeated lines between the two changes.

A text file between 1 MB and 5 MiB is compared like a smaller one: GitHub's answer for its path holds no text, so the hub reads its blob and takes it only in its full size.
Before that was added, 20 of the 268 heads compared on 2026-12-27 lost their reviews as `too_large`; the ones a clone could still show all changed `docs/platform/spec/03-api.md` (1.2 MB).

What names a row and which script judges it is read from the two sides and their merge base, never from the new head.
So a file that holds both rows of a conflict gets a new review.
That includes a row one side changed beside the rows the other side put in when it took that row out: one of them may be the same row renamed.
Without that changed row the reviews stay: of a row one side renamed and the other changed, as in a file whose first column holds the value, the renamed one may stand alone.
Of a row one side took out without putting others in and the other changed, the changed row may stand or none, because no row says which side is right.
A blank first line or a carriage return neither side has gets a new review as well.
A list of runs or measurements keeps the column `ignored_until` while one side has it, as its script does, and a row may carry the time without the column.
A script judges only a file whose whole header is one its lists have and whose rows all have its width on both sides, else the row of either side stands as in every other CSV file, and of a row both sides changed a time counts only in the form the script writes.
In every other CSV file a value more or less makes another row.
Two measurements of the same millisecond are of one time, as the script writes and compares them.
Of a measurement both sides changed, the newer row stands, as the script keeps it.
The platform's own merge of such a list keeps the row of the only side that measured instead, also an older one ([ADR-3037](3037-the-platform-merges-the-generated-lists-by-their-rows.md)).
It merges a list as a whole or not at all, so such a row stands only in a list that is the platform's result in every row: every time has milliseconds, and no row was measured by both sides.
The order of the other rows is not compared.
The harm accepted with it: where code reads a CSV file as its data or configuration, a resolution can take the row of either side without a review; the checks at the new head are what covers it.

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
  One of a repository the organization lists for the overview only keeps its review comments, so there is no record to carry; the reduced review of ADR-1193 stays there.
  One of a repository the hub's GitHub App is not installed for cannot be compared, and its review lapses as before.
  One outside the core repositories whose head no session named within the last day, for example a head pushed past the platform, is reviewed again.
- Outside the core repositories the hub marks Ready and merges by itself only with the switch `pull_records_outside_hub`.
  Without it a person does both, and the page of the pull request and the answers to a device show the carried reviews.
- A comparison costs at most two reads per commit after the reviewed head, two of the changes, one per 50 files and one of the history of the base branch; outside the core repositories one of the pull request more.
  The two reads of a commit are its parents and, for a merge, whether the merged commit is on the base branch, or else the files it changed.
  Each file whose mode, content and patch alone do not prove the same change costs up to six more for its texts, twice as many where it is over 1 MB; no text of a CSV file is read.
  Each Markdown file the base branch no longer has costs one more, the changes of the base branch.
- The commands for the same comparison by hand are `python3 scripts/review_carry_proof.py --help`; the script loads the hub's own comparison.
  A clone does not hold the history of the base branch, so the script cannot name `retargeted`: look at the page of the pull request for it.
