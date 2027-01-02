# ADR-3588: A CSV file is no change, and a conflict in a Markdown file keeps the reviews

Status: Accepted (2026-12-27), on the owner's order of that day.
It amends [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md): a commit that changes only CSV files voids no review, the rows of a CSV file are no longer judged, and a conflict in a Markdown file keeps the reviews.
For [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) it means that the head with the rows needs the light checks again and that its reviews are carried.
It amends [ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md) point 8: an entry of a list that came back voids no review either.
It amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), [ADR-1193](1193-reduced-review-of-merge-only-and-markdown-only-heads.md), [ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md),
[ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), [ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md) and [ADR-3099](3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md) where they name the heads that keep their review records.
Amended on 2027-01-02 by [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md#amendment-of-2027-01-02-every-clean-merge-keeps-the-reviews): where this decision gives a clean merge of the base branch a new review because the comparison proves nothing, it describes a defect of the hub and no rule.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: Where the reviews are records, Review 1 and Review 2 stay valid at a head whose own commits change nothing but CSV files, and at a head whose merge of the base branch conflicted in nothing but Markdown and CSV files.
  The hub proves both by its comparison of the two heads, and the light checks run again at the new head.

(Numbered after its pull request, `adr/README.md`.)

## Context

- DFXswiss/agent#3406 had Review 1 and Review 2 without a defect.
  One commit then added one CSV file with one measured row, and the hub carried no review to the new head.
  So no light check started, and the pull request stood still.
- By ADR-2930 any commit of the branch's own voided the reviews, a conflict in a CSV file kept them only when its rows could be proved, and a conflict in a Markdown file voided them.
- The owner's order, in the owner's words: «messzeilen sind csv dateien, csv datein zählen nicht als änderung / auch bei merge conflicts in md oder csv dateien zählt es nicht als ändeurng und darf nicht nochmals review 1 verlangen / stelle sicher dass das korrekt umgesetzt wird»

## Decision

1. **A CSV file is no change.**
   A review record stays valid at a later head that differs from the reviewed one in nothing but files whose name ends with `.csv`, in any letter case: added, changed or removed, under any path, in any repository.
   It does not matter whether the head also takes the base branch in, and no row is read.
2. **A conflict in a Markdown file is no change.**
   A head that takes the base branch in keeps the reviews when the files whose conflicts were resolved end with `.md` or `.csv`, in any letter case.
   How such a file was resolved is not judged.
3. **A Markdown file changed without a conflict is a change.**
   That holds for a commit of the branch's own and for an edit made in the merge commit, also when other files of the same merge were in conflict.
4. **What stays a change.**
   - A head that changes a CSV file and anything else.
   - A rename from or to a file that is no CSV file, such as `x.py` to `x.csv`: it removes or adds the other file.
     A rename from one CSV file to another is one removed and one added CSV file, so it is no change; whether GitHub calls it a rename depends only on how alike the two texts are.
   - A CSV file that is, was or becomes a program (mode `100755`), a symbolic link or a submodule, also when a later commit takes that back.
   - A commit or a merge that changes another file and a later one that takes this back: each commit and each merge is judged by itself.
   - An edit of a Markdown file in a merge in which that file was not in conflict, also when it was in an earlier or later one.
5. All other conditions of ADR-2930 stay: the working branch as base, never changed or rewritten, no open merge blocker, no release pull request, at most 20 commits since the reviewed head.
6. The carried record names the new head, so what follows a clean Review 1 follows here too: the hub starts the light checks of that head, and heavy runs wait for them (ADR-3478).
   Nobody orders, demands or gives a new Review 1 for such a head.

### How the hub proves it

7. The comparison runs where that of ADR-2930 runs, in the pass of the hub's reader (`agent_hub.pulls.review_carry`), never in a request.
8. It walks from the new head back along the first parent to the reviewed head.
   Each commit is a merge of the base branch, or it has one parent and changes nothing but CSV files that are plain data files before and after it (`Reads.only_lists`).
   The file entries of both sides of that commit show it, so a changed mode counts also when a later commit takes it back.
   Every answer of GitHub has to name what it was asked for: a commit itself and its parents, a comparison both its ends, an entry its commit, a text its blob.
   The files of such a commit have to be the same in GitHub's answer for the commit and in its comparison with the parent.
   An answer for another commit, or two that contradict each other, prove nothing (`unreadable`).
9. Every merge on that way is judged by itself, against its own two parents and their merge base (`_merged`, `agent_hub.pulls.own_change`).
   The two ends alone prove nothing: a conflict of the first merge would then excuse a later edit of the same file.
   - Two parents with more than one merge base prove nothing, because Git merges those first, into texts no commit holds.
     Such a head gets a new review (`unreadable`); it takes a commit of the pull request itself in the base branch.
   - A CSV file is left out when it is a plain data file at all four commits: mode `100644`, no program, link or submodule.
   - Every other file has to be the same change or the automatic merge of both sides, as ADR-2930 says.
   - A Markdown file that is neither is judged by its texts at the merge base and at both parents (`conflicted`).
     It was in conflict when one side removed the file the other changed, or when Git's own merge of the texts leaves a conflict.
     The hub has no Git, so the module follows the steps of Git's default merge: its histogram comparison with the classic one behind it, the moves of a change among repeated lines, and the joining of changes that touch.
     So paragraphs, sections and other repeated or blank lines are matched as Git matches them.
     Newer versions of Git compare a moved change once more; where that decides, both ways have to conflict.
     Where it is not told, the head gets a new review.
     It has to be a plain data file too.
   - A repository can name another merge for its files in `.gitattributes`, such as `*.md merge=union`, and Git then merges what its default merge leaves in conflict.
     So no such file, in the directory of the Markdown file or above it, at any of the four commits, may name one for it (`merged_by_default`).
     Any word on `merge` or `binary` and every attribute the files define themselves counts, unless the ending of the pattern rules the file out.
     Where one side removed the file, no attribute settles the conflict, so none is read.
   - A rename only one side of the comparison names is read as one removed and one added file.
     So a program that is moved over a Markdown file in conflict counts as a removed program.
   - When the base branch has the file no more, GitHub's comparison of the merge base with the merged commit has to name it removed, not renamed, and that answer has to be whole.
     When the pull request renamed the file, it was in no conflict under its earlier name.
10. The proof is stored as `lists` when a CSV file or a Markdown conflict was left out, else as `patch`; no column and no value is new.
    The stored merge bases are the old one of the first merge and the new one of the last.
11. `scripts/review_carry_proof.py` gives the same answer in a clone, from the same module.
    It takes every path as that very name, counts the files before it loads a patch, and loads none of a CSV file that is a plain data file.

### CSV files that decide something

12. In this repository the lists of test runs and response times with their entries (`docs/platform/test-results*`, `docs/platform/measurements/response-times*`) decide checks: `heavy test rows`, the check of the response times and the release gate read them.
    The count of requests (`request-counts.csv`), where a repository has it, belongs to them.
    The other CSV files are measurements for readers.
13. The owner's rule accepts that such rows change without a review.
    What covers them is that every check that reads them runs again at the new head: no light check is carried, and no workflow leaves a commit of only CSV files out.
    In another repository a CSV file may be data the code reads; there too only the checks of the new head cover it.

## Consequences

- A pull request whose heavy runs passed enters their rows and needs only its light checks again.
- In a repository whose `.gitattributes` names another merge for Markdown files, a conflict in one gets a new review.
  What a person sets in a clone alone, such as a merge driver in `.git/info/attributes` or an option of `git merge`, stands in no commit, so neither the hub nor the script sees it.
- Text in a Markdown file that was in conflict reaches the base branch without a review, also a document that states a rule.
- Some conflicts the hub cannot prove get a new review.
  They are the few where the versions of Git differ, a file whose comparison costs more than 5 million steps or that has more than 200,000 lines, and a part Git itself compares only by estimates.
  All files and merges of one comparison share 50 million steps; what is not told within them is not proved.
  So do a Markdown file one side renamed while the other removed or renamed it, one the base branch renamed, and one over 5 MiB.
  So does a Markdown file in conflict that the pull request renamed, when its resolved text is so different that Git and GitHub name no rename any more.
  So does a new Markdown file that is in conflict only because the base branch renamed its directory: its texts hold no conflict.
- The reduced review of ADR-3099 reads merges alone, so a conflict in code that is resolved after a commit of only CSV files gets the full review.
- Repositories whose reviews are comments keep their rules (`docs/a38.md`, "Reduced review of a later head").
- A commit of only CSV files costs two more reads of GitHub, its files and its comparison with the parent, and one more per 50 files for their modes.
- A head with several merges costs the reads of a comparison once per merge.
- An edit by hand in a merge gets a new review also when a later merge took it back; until 2026-12-28 only the two ends were compared.

## Alternatives considered

- **Keep judging the rows of a CSV file**: the same rows may be changed by a commit, so the judgement would protect nothing.
- **Compare only the two ends of a line of merges**: an edit of a Markdown file in a later merge or commit then hides behind an earlier conflict in the same file.
- **Take the attributes as Git does, pattern by pattern**: the hub has no Git, and a pattern read wrongly would excuse an edit; a word too many costs a review.
- **Accept every Markdown file once one file of the merge was in conflict**: an unrelated text could be rewritten in the merge commit without a review.
