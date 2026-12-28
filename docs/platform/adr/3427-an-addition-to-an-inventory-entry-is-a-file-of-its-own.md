# ADR-3427: An addition to an inventory entry is a file of its own

Status: Accepted (2026-12-27), on the owner's order of that day that a finished pull request merges without taking `develop` in again unless its own files really conflict.

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: What a pull request adds to an existing entry of the hub call inventory is a new file beside the entry, so two pull requests that add to the same entry do not conflict.

(Numbered after its pull request, `adr/README.md`.)

## Context

- 308 merges of `develop` into the branches of 97 pull requests were replayed with git on 2026-12-27.
- [ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md) removed the largest cause, the result lists: of the 41 merges after #3366 (16:47 UTC) one still had a conflict there, in a branch from before that decision.
- 24 of these 41 had a conflict in other files.
  In 13 of them code, tests or contracts conflicted, and in one both sides had changed the same Markdown text.
  In the other 10 both sides had only added lines to the same Markdown file, five times in an entry of the [hub call inventory](../hub-call-inventory.md).
- An entry is one file already, but pull requests append their measurements to the end of the same few entries: V1, V7, V33 and F-PR2752 have more than 300 lines each.
- Such a conflict makes the pull request unmergeable on GitHub and, being in a Markdown file, voided its reviews at that time ([ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md)).
- The hub's records of the 680 pull requests into `develop` that were opened or merged from 2026-12-26 00:00 to 2026-12-27 21:00 UTC show what a new head costs.
  - 194 of the 592 merged ones have a time from their first finished head (Review 1 clean, light checks green) to the merge, all of 2026-12-27; for the others the hub has no head with both on record.
    The median is 2 minutes, one in ten took 29 minutes or more, and the longest took 342.
  - 164 of these 194 merged at that first finished head, 8 hours of waiting together.
    The other 30 got a new head first and waited 48 hours together, 44 minutes in the median.
  - At least 766 of 1,575 Reviews 1 and 349 of 1,137 Reviews 2 were given although an earlier head of the same pull request had a clean one.
  - From 2026-12-27 11:19 UTC, the first comparison on record, the hub compared 268 new heads with a reviewed one: 172 held a commit of their own, 49 kept the review, 27 changed the pull request's own change in the merge, and in 20 a file or the comparison was too large to read.
  - 1,165 heads of 296 pull requests have an entry for the light checks; it also stands for a head whose checks only waited for Review 1, so the records do not say how many of these runs were repeats.
    In the 28 tasks with a single pull request, that pull request took 7 runs of `test.run` in the median and 61 at most.

## Decision

1. **An addition is a file.**
   What a pull request adds to an entry that is on `develop` goes into `<ID>.PR<its number>.md` beside the entry, such as `V7.PR3427.md`.
   It opens with its name as the heading and holds the added list items.
2. **An entry is its file with its additions.**
   `tests/platform/hub_call_inventory.py` joins them in the order of the numbers, so every test that reads an entry reads both.
3. **An existing entry does not grow.**
   `scripts/inventory_additions.py` counts per entry the lines added to and removed from the files `develop` has, and fails the light check when more were added.
   Replacing a line that is no longer true stays allowed, and two pull requests that replace the same line do conflict, because they contradict each other.
   Folding additions into their entry is allowed too, when their files go in the same pull request.
4. **A branch from before this decision is exempt**, also after it took `develop` in.
   Otherwise the rule itself would send every open pull request that appended to an entry back for a new head.
   A branch rebased onto a `develop` that has the rule began there, so the rule holds for it.
   The merge queue does not judge this, because its squashed commit does not show where the branch began.

## Consequences

- Until the last branch from before this decision is merged, two of them can still conflict in an entry.
- A long entry has several files beside it; a person who reads it opens them too.
- [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) stayed as it was here; since [ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md) a conflict in a Markdown file voids no review, but such a conflict still costs a new head and its light checks.
- Additions to ADRs and to the other inventories, the other five of the 10 merges, stay as they are.

## Alternatives considered

- **`merge=union` in `.gitattributes`**: GitHub does not use it for its merge ([ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md)).
- **Reviews that survive such a conflict**: the pull request would stay unmergeable on GitHub until it has a new head, and the owner's rule then named only a pure base merge and a conflict in a CSV file.
  Since [ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md) it names a conflict in a Markdown file and a commit of only CSV files too; the first reason stays.
- **A blank line or a marker between additions**: both sides still insert at the same place, so git still sees a conflict.
