# ADR-014: Pull-request data model deferred (KONZEPT §11, §14.7)

Status: Accepted (2026-11-21); amended by [ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md)
(2026-12-04): the hub keeps the merge state of each link and a sealed conflict notice (amendment below); superseded
for the core repositories' pull requests by [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)
(the owner's decision of 2026-12-14, amendment below); amended by ADR-1316 D-2 (2026-12-22): `hub.pr_link_pull`
names the repository and number of a linked pull request of any repository (amendment below)

- [KONZEPT](../KONZEPT.md): §11, §14.7
- Deviates from DESIGN.md: no
- Summary: Pull-request data model deferred

## Context
KONZEPT §11 states that a detailed relational model for pull requests and their links was deliberately postponed; §14.7 lists it as "later".
PR identifiers, titles and URLs are confidential under ADR-003.

## Decision
- v1 has **no PR tables** at the hub or in the runner store.
- PR data exist only inside encrypted `operation.params` / `operation.result` events (`github.create_pull_request`, `github.get_pull_request`, `github.comment`).
- Duplicate protection for PR creation uses the dedupe tag over (repo, head, base) plus a deterministic check for an open PR with the same head/base at GitHub.
- Clients show PRs created by a task by decrypting its operation results.

## Consequences
- No cross-task PR overview in v1; a later ADR can add an encrypted PR index (scope `wg`) without schema changes at the hub.

## Addendum (KOR-48, 2026-11-24)
[ADR-084](084-fix-conflicts-by-merge-commit.md) adds only what the "Fix conflicts" button needs: the opaque
`hub.pr_link` of ADR-072 gains a sealed body (repository and number, AEAD under the workgroup key, bound to task and
origin), a list per workgroup and task, and links a person makes by address.
The hub still holds no plaintext pull
request data and no PR table with states; states are read fresh from GitHub through a device.
The detailed model of
§11 Punkt 7 stays deferred.

## Amendment (2026-12-04, ADR-608)
[ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) replaces "no PR table with states; states
are read fresh from GitHub through a device" of the addendum above: the hub keeps the merge state the device of the
task's newest main session last read for each link (`hub.pr_link_watch`: `clean`, `conflict`, `checking`, `merged`,
`closed`, when it was read, an opaque conflict key and when a session was told) and at most one sealed conflict notice
per link (`hub.pr_link_notice`), so every session on a conflicting pull request is told and `pr list` needs no
device read for a recent settled state (`pr show` neither, except for a kept `conflict`, which it reads through a
device because "Fix conflicts" needs the pull request).
Both tables name a link only by its opaque tag and epoch; the hub still holds
no plaintext pull-request data (no repository, number, branch, path, title or URL), and a stale or `checking` state of a
link without an outcome is still read fresh through a device (a link with an outcome shows it, and no client reads
it by itself: agent-platform never, the web only on a person's "Check again"; contracts/changes/PR-LINKS.md).
The detailed model of §11 Punkt 7 stays deferred.
## Addendum (ADR-650, 2026-12-04)
[ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md) adds `hub.pr_involvement`: per operation that
touched a pull request the same opaque tag and sealed body as a link, with the acting task and session, the role and
the time.
It holds no plaintext pull-request data and no states either.


## Amendment (2026-12-14, ADR-1137)
[ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) records the owner's decision of
2026-12-14, which supersedes this ADR for the pull requests of the core repositories of `docs/a38.md`.
The owner's words, as ADR-1137 quotes them:

> Ich will, dass Agent vollständig Bescheid weiß über alle Pull-Requests der Repos, welche Agent aktiv monitort.
> Alle Repos, die wir als Core-DFX-Repos deklariert haben, müssen zwingend fortlaufend aktiv gemonitort werden von Agent.
> Alles läuft zentral auf dem Agent Hub, kein anderes Gerät.

> In einer zentralen Datenbank müssen diese Pull Requests alle dokumentiert sein mit dem aktuellen Zustand.
> Nicht ein veralteter Zustand, immer der aktuellste Zustand.

> All diese Informationen müssen vollständig gesynkt in der Hub-Datenbank liegen.

For those repositories the hub keeps the current pull request state in the clear in the tables of ADR-1137 section 4
(`hub.core_repo`, `hub.core_branch`, `hub.core_pull`, `hub.core_check`, `hub.core_review`, `hub.core_pull_change`,
`hub.core_pull_task`), of its follow-up TASK-GLANCE (`hub.core_pull_stage`, `hub.core_pull_revert`) and of ADR-1035
amendment 1 (`hub.core_pull_ignore`, a person's ignored core pull requests, #1117); each row names its organization
and a listed core repository, `hub.core_pull_ignore` through its row of `hub.core_pull`.
Everything else of this ADR stays: no other pull request table at the hub or in the runner store, and for every other
repository the hub holds no plaintext pull request data (the link tables above keep only opaque tags, sealed bodies
and states); amended for `hub.pr_link_pull` below.
`tests/platform/hub/operations/test_register.py::test_no_pull_request_table` pins both.

## Amendment (2026-12-22, ADR-1316 D-2)
Decision D-2 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) has the hub store the repository and number of every
linked pull request in the clear.
Its first part (contracts/changes/PR-LINK-PULLS.md) adds one named exception for every other repository:
`hub.pr_link_pull` keeps, per opaque tag of a link, the repository (`owner/name` in lower case) and the number, and
the hub's own read of whether that pull request is open, merged or closed.
No title, branch, head, path, URL or text of a pull request is kept there.
The same part keeps the names of the repositories the installation reaches in `hub.installation_reach` (no pull request
data; it is no pull request table).
Everything else stays as above; `test_no_pull_request_table` names the table and allows exactly these two columns.

## Alternatives considered
Plaintext PR table at the hub (violates §5); encrypted PR index events now (scope creep against the explicit deferral).

## Deviation from DESIGN.md
None (DESIGN §24.5 "pull requests are read, not owned" is compatible).
