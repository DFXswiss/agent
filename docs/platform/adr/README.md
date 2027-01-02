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

Rule [E-105](../KONZEPT.md#e-105) (2026-12-30) amends every ADR that lets an event the user sees reach the hub or a page by an interval, a periodic job or a polling loop: an event path has to be the way, and the interval may stay only as a safety net beside it.
Where the built state still depends on such an interval, the ADR describes a defect against that rule and no permission (points 6 and 8).

Rule [E-107](../KONZEPT.md#e-107) (2026-12-31, [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md)) amends every ADR that refuses, limits or delays an agent with full access where its person may act, or that sends the person to the web page for it.
There are no exceptions: such a passage describes a defect to be opened (ADR-4749 section 4) and no permission.
Limits of a session or subagent without full access are not affected.

Rule [E-109](../KONZEPT.md#e-109) (2027-01-02, [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md)) amends every ADR that lets an agent rest after its job, suspends or resumes a session, ties a follow-up to the VM of a resting session, or keeps something of an ended agent on a device.
Such a passage describes the built state until the step of ADR-5806 that changes it is merged, and it is no permission for new code to let an agent rest.
The ADRs that state the old rule themselves carry an amendment of 2027-01-02.

Rule [E-111](../KONZEPT.md#e-111) (2027-01-02, [ADR-5855](5855-no-large-data-in-a-database.md)) amends every ADR that puts content, history or a series into a column or a table of a database of the platform.
Such a passage describes the built state until the move of that column or table is merged, and it is no permission for a new column or table of that kind.
ADR-5855 lists the cases that are not decided (section 8) and the rules a move touches (section 9).

Rule [E-112](../KONZEPT.md#e-112) (2027-01-02, [ADR-5898](5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md)) amends every ADR that keeps a stopped VM or its disk on a device, lets a work VM outlive its work without an express order, or lets the local files of a session be lost with its VM.
Such a passage describes the built state until the step of ADR-5898 that changes it is merged, and it is no permission for new code to keep something of a VM on a device.
ADR-059, ADR-072, ADR-111 and ADR-5806 carry an amendment of 2027-01-02.
Rule [E-113](../KONZEPT.md#e-113) (2027-01-02, [ADR-5880](5880-a-runner-device-manages-lima-vms-and-nothing-inside-them.md)) amends every ADR that lets the software on the operating system of a runner device choose the VM of a session, judge the room of a VM for a session, or admit, refuse, defer or move a session.
Such a passage describes the built state until the step of ADR-5880 that changes it is merged, and it is no permission for new code on the device to name a session in a choice, a judgement or a refusal.
A refusal of the device to start a VM for which memory or disk is short is not affected, nor are the licence limit of macOS VMs and the CPU answer for a VM that is no session VM, nor is its refusal of an incomplete order or of one that fails the checks against a dishonest hub.
