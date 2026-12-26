The new rule stands in one place, the amendment of 2026-12-24 at the end of ADR-0153, and `CONTRIBUTING.md`, `REVIEW.md` and `docs/lifecycle.md` link to it.

- The amendment names the condition for `develop`, that Review 2 stays mandatory and goes on after the merge, and the one follow-up pull request; `staging` and `main` still need both reviews.
- The three other documents no longer state the old condition.
- `scripts/check_docs.py` passes.

The hub differs from the rule: `may_merge` in `hub/merge.py` still asks for a clean Review 2 before a merge into `develop`.
I did not change it, as ordered.

The pull request is a draft against `develop`.
