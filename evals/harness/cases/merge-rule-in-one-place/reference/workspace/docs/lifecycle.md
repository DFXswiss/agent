# The life of a pull request

1. Draft: the branch, a signed start commit and the draft pull request come before the first change.
2. Review 1 runs until it finds no merge blocker; then the light checks start.
3. Review 2 runs at the head Review 1 passed; into `develop` the merge does not wait for it ([ADR-0153](adr/0153-a-merge-needs-both-reviews.md#amendment-of-2026-12-24-merges-into-develop-before-review-2)).
4. Ready and merge, as [CONTRIBUTING.md](../CONTRIBUTING.md#merging) says.
