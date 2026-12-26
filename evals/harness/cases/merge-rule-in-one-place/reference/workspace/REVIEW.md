# Reviews

## The two reviews

Review 1 reads the whole change at its head and records its result.
Review 2 follows after a clean Review 1, with fresh context, at the same head.
Which of the two a merge waits for says [ADR-0153](docs/adr/0153-a-merge-needs-both-reviews.md), for `develop` its [amendment](docs/adr/0153-a-merge-needs-both-reviews.md#amendment-of-2026-12-24-merges-into-develop-before-review-2).

## Findings

A merge blocker holds the merge; a to-do does not.
A finding is repaired in the pull request it was found in, one of a Review 2 that ends after the merge as the amendment above says.
