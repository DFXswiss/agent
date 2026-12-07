# ADR-014: Pull-request data model deferred (KONZEPT §11, §14.7)

Status: Accepted (2026-11-21)

- [KONZEPT](../KONZEPT.md): §11, §14.7
- Deviates from DESIGN.md: no
- Summary: Pull-request data model deferred

## Context
KONZEPT §11 states that a detailed relational model for pull requests and their links was deliberately postponed; §14.7 lists it as "later". PR identifiers, titles and URLs are confidential under ADR-003.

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
origin), a list per workgroup and task, and links a person makes by address. The hub still holds no plaintext pull
request data and no PR table with states; states are read fresh from GitHub through a device. The detailed model of
§11 Punkt 7 stays deferred.

## Addendum (ADR-650, 2026-12-04)
[ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md) adds `hub.pr_involvement`: per operation that
touched a pull request the same opaque tag and sealed body as a link, with the acting task and session, the role and
the time. It holds no plaintext pull-request data and no states either.

## Alternatives considered
Plaintext PR table at the hub (violates §5); encrypted PR index events now (scope creep against the explicit deferral).

## Deviation from DESIGN.md
None (DESIGN §24.5 "pull requests are read, not owned" is compatible).
