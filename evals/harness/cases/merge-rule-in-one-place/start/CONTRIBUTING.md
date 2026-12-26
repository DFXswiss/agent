# Contributing

## Documents

- One sentence per line, and no line over 400 characters; `python3 scripts/check_docs.py` names every finding, dead links included.
- Each fact stands in one place, and every other place links to it.
  The decision on a rule of merging is an ADR; the other documents name the subject and link there.
- A changed decision is an amendment at the end of its ADR (`## Amendment of <date>: <subject>`); the sentences above stay as they were decided.
- A rule is stated as a rule, without a quotation of the person who decided it.

## Merging

- A feature pull request goes into `develop`.
- It is merged when Review 1 and Review 2 are both clean at its head, both light checks are green and nothing conflicts.
- A release goes from `develop` to `staging` and from there to `main`, each by a pull request of its own.
