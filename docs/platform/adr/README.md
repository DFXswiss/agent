# Architecture decision records

All ADRs are accepted as of 2026-11-21 and binding together with `docs/spec/`.

The files of this directory are the list; each file name starts with the ADR's number. After its status paragraph
and a blank line every ADR names the KONZEPT sections it implements (`- [KONZEPT](../KONZEPT.md): …`, from ADR-057 on
as links to the anchors of KONZEPT.md) and whether it deviates from DESIGN.md (`- Deviates from DESIGN.md: …`); the
former index text follows as `- Summary: …` where it differs from the title. `tests/platform/test_docs.py` checks
these lines, `tests/platform/test_konzept.py` their links.

There is no table of the ADRs here: every pull request that added an ADR added a row at the same place, so after each
merge every other pull request with a new ADR conflicted in this file.

A new ADR takes the number of the pull request that adds it (`NNN-<slug>.md`, `ADR-NNN`): that number is unique
without any reservation, while "the next free number" was taken by several open pull requests at once. A superseded
ADR keeps its file and is marked `Superseded by ADR-NNN`.
