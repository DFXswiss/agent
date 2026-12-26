# ADR-0153: A merge needs both reviews

- Status: accepted, 2026-11-20

## Decision

1. A pull request is merged only with a clean Review 1 and a clean Review 2 at exactly the merged head.
2. A new commit makes both reviews void.
3. This holds for `develop`, `staging` and `main`.

## Reasons

Two pull requests were merged with a finding that nobody repaired afterwards.

## Amendment of 2026-12-24: merges into develop before Review 2

1. A pull request into `develop` may be merged as soon as Review 1 is clean and both light checks are green at the same head, and nothing conflicts.
2. Review 2 no longer holds this merge but stays mandatory: it is requested for the same head after the clean Review 1 and goes on after the merge.
3. Its findings are repaired at once, in one follow-up pull request.
4. Merges into `staging` and `main` still need both reviews, as decided above.
