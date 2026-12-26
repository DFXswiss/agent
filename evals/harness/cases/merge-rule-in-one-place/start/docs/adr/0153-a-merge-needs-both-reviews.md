# ADR-0153: A merge needs both reviews

- Status: accepted, 2026-11-20

## Decision

1. A pull request is merged only with a clean Review 1 and a clean Review 2 at exactly the merged head.
2. A new commit makes both reviews void.
3. This holds for `develop`, `staging` and `main`.

## Reasons

Two pull requests were merged with a finding that nobody repaired afterwards.
