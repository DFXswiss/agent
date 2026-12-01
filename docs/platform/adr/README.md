# Architecture decision records

An ADR whose status is `Accepted` is binding together with `docs/platform/spec/`.

The files of this directory are the list; each file name starts with the ADR's number. After its status paragraph and a
blank line every ADR names the KONZEPT sections it implements (`- [KONZEPT](../KONZEPT.md): …`; ADRs up to 056 keep the
numbers of the short version that "Frühere Nummerierung" in KONZEPT.md maps, from ADR-057 on they are links to the
anchors of KONZEPT.md) and whether it deviates from DESIGN.md (`- Deviates from DESIGN.md: …`); a short summary follows
as `- Summary: …` where the title alone does not say it. `tests/platform/test_docs.py` checks these lines,
`tests/platform/test_konzept.py` their links.

There is no table of the ADRs here: every pull request that added an ADR added a row at the same place, so after each
merge every other pull request with a new ADR conflicted in this file.

A new ADR takes the number of the pull request that adds it (`NNN-<slug>.md`, `ADR-NNN`): that number is unique
without any reservation, while "the next free number" was taken by several open pull requests at once. A superseded
ADR keeps its file and is marked `Superseded by ADR-NNN`.
