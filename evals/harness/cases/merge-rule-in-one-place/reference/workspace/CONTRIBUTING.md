# Contributing

## Documents

- One sentence per line, and no line over 400 characters; `python3 scripts/check_docs.py` names every finding, dead links included.
- Each fact stands in one place, and every other place links to it.
  The decision on a rule of merging is an ADR; the other documents name the subject and link there.
- A changed decision is an amendment at the end of its ADR (`## Amendment of <date>: <subject>`); the sentences above stay as they were decided.
- A rule is stated as a rule, without a quotation of the person who decided it.

## Merging

- A feature pull request goes into `develop`.
- When it may be merged, and how Review 2 follows, says the [amendment of ADR-0153](docs/adr/0153-a-merge-needs-both-reviews.md#amendment-of-2026-12-24-merges-into-develop-before-review-2).
- A release goes from `develop` to `staging` and from there to `main`, each by a pull request of its own.
