# Architecture decision records

An ADR whose status is `Accepted` is binding together with `docs/platform/spec/`.

The files of this directory are the list; each file name starts with the ADR's number.
After its status paragraph and a
blank line every ADR names the KONZEPT sections it implements (`- [KONZEPT](../KONZEPT.md): …`; ADRs up to 056 keep the
numbers of the short version that "Frühere Nummerierung" in KONZEPT.md maps, from ADR-057 on they are links to the
anchors of KONZEPT.md) and whether it deviates from DESIGN.md (`- Deviates from DESIGN.md: …`); a short summary follows
as `- Summary: …` where the title alone does not say it.
`tests/platform/test_docs.py` checks these lines,
`tests/platform/test_konzept.py` their links.

There is no table of the ADRs here: every pull request that added an ADR added a row at the same place, so after each
merge every other pull request with a new ADR conflicted in this file.

A new ADR takes the number of the pull request that adds it (`NNN-<slug>.md`, `ADR-NNN`): that number is unique
without any reservation, while "the next free number" was taken by several open pull requests at once.
A superseded
ADR keeps its file and is marked `Superseded by ADR-NNN`.

Rule [E-66](../KONZEPT.md#e-66) (2026-12-08) amends every ADR that has the hub delete, purge, prune, expire,
overwrite or reset data it received: the live tables change as the ADR says, but the old row is kept in
`hub.row_history` or in the archive `hub.<table>_removed`, which no API reads ([ADR-111](111-bounded-hub-storage.md)
§7, [02-data-model.md](../spec/02-data-model.md) principle 6 and §2.10).
The places that stay unchanged, each with
its reason, are listed in [KONZEPT, Offene Abweichungen](../KONZEPT.md#d-offen).
Deletions on a device (VMs, files and
local stores of runners, guests, browsers and the agent tool) are not the hub's and are not affected.

Rule [E-105](../KONZEPT.md#e-105) (2026-12-30) amends every ADR that lets an event the user sees reach the hub or a page by an interval, a periodic job or a polling loop: the event path is the way, and the interval stays only as a safety net beside it.
Where the built state still depends on such an interval, the ADR describes a defect against that rule and no permission ([CONTRIBUTING.md](../../../CONTRIBUTING.md#hard-rule-every-event-reaches-the-user-in-under-one-second-event-based), points 6 and 8).
