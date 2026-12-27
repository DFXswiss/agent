# ADR-855: The platform's merge checks the migration numbers itself, with or without CI

Status: Accepted (2026-12-09; task c92f3ca0 of the owner's instruction after the two duplicates of the day).
Amends
[ADR-386](386-migration-numbers-of-parallel-pull-requests.md) §1: the refusal at the merge that §1 decided is now
also made by `github.merge`, not only by a required status.
Section 3's decision D-855-1 is answered by the owner's order of 2026-12-21 (ADR-1921 correction): `agent/migrations` is no required check of `develop`.
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper is gone, so section 1's refusal text is no longer the keeper's note - it is `github.migration_note.merge_refusal` (the former `keeper_migrations.note` and `merge_refusal`);
no platform commit renames a migration on a task branch, the session learns of a collision only from the status `agent/migrations` and the refusal of `github.merge` (`github.migration_note.merge_refusal`), which now carries the keeper's note;
the keeper's notice to an idle or suspended session has no counterpart yet (open, status of P9a in ADR-1316); and the transfer kinds `keeper_export` and `keeper_import` are refused.

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: Since the owner's decision of 2026-12-09, 12:10 CET, pull requests that passed their review are merged into develop while CI does not run, and with it no check of the migration numbers; within three hours develop got hub 0100 twice and hub 0101 twice.
  `github.merge`, the operation every task and orchestrator merges with, now assesses the pull request against the current tip of its base right before it merges and refuses a merge that would leave a number twice, a gap or a changed base migration, with the number to take.
  Merges on GitHub's own page are not held by `agent/migrations`: no ruleset of `develop` requires it (owner order of 2026-12-21; the amendment of 2026-12-27 of ADR-1921 requires the light checks alone); they are checked only after the fact, by the static job on the push to develop.

## Context

- 2026-12-09: hub `0100_github_webhooks` (fd45be0) and `0100_session_model_binding` (9d0dfe7), then hub
  `0101_session_model_binding` (1484310) and `0101_github_delivery_sealed` (8d09e2e) reached develop.
  A hub of that
  state refuses to start (`migration_invalid`) or, after a repair, applies migrations in another order than its
  database did.
- The check exists since ADR-386 §2 (`migration_numbers.assess`), but only as the commit status `agent/migrations`,
  posted by the CI controller per poll, and in the static job (`scripts/check_migrations.py`) on the merge result of a
  push.
  Neither stopped the merges of the day: the static job does not run while CI is held, and the status stops a
  merge only as a required check that is posted.
  `github.merge` read the
  pull request, the workgroup's criteria and, where configured, the checks - never the migrations.
- A status computed before another merge stays green after it (ADR-386 §1, the three minutes between #320 and #370):
  only a check at the moment of the merge sees the base the merge lands on.

## Decision

### 1. `github.merge` checks the migrations at the merge

On a base that declares series (`.agent/migrations.json`, read from the base), `github.merge` assesses the pull
request's files (GitHub's `pulls/{n}/files`, merge base to head) against the file names of each series directory on
the **current tip** of the base, with the same function as the status (`migration_numbers.assess`):

- in the pre-check, and again in the executor right before `PUT …/pulls/{n}/merge`, so a number another merge took
  after the pre-check is not missed;
- any finding (`taken`, `duplicate`, `gap`, `name`, `changed`, `requires`) refuses the merge with `merge_outdated`;
  the message is the branch keeper's note (`keeper_migrations.note`, ADR-386 §3): each finding with its own fix, the
  renames of a numbered series from the free number in the branch's own order ("0101_x.sql: 0101 is taken on develop;
  rename it to 0103_x.sql"), the closing sentence of a branch or of a repair, then the way to make the change
  (`github.merge_base`, commit with `merge: true`, push, merge the new head), cut to the 1024 printable ASCII characters
  of an operation's message - `keeper_migrations.merge_refusal`;
- a repair of a duplicate on the base (ADR-504 §7) whose `released.txt` cannot be trusted yet does not block when its
  renames keep the files' bytes (in an ID series: change only `-- requires:` lines): the status `agent/migrations`
  stays red for it ("the review decides which files are unreleased"), and the merge, which comes after that review,
  leaves the decision to it - otherwise no repair of today's duplicates on develop could be merged through the
  platform.
  A repair that also edits a migration, leaves a version twice or a gap, or moves a released file blocks;
- it holds whether or not any CI runs and whatever the workgroup's merge criteria say.
  No new error code: the head is
  outdated against its base, which `merge_outdated` already tells sessions and auto-merge (ADR-695).

A base without a declaration, a pull request that touches no series directory, and a declaration that does not fit
check nothing: the static check of the base reports a broken declaration, and refusing here would also refuse the
merge of its fix.

Permissions (ADR-681 §2): the declaration and the directories are `contents`, which every merge token holds; the pull
request's files need `pull_requests: read`.
Since PR #1002 every App token of `github.merge` holds it (the merge reads
the pull request itself, which GitHub refuses without it on a private repository, ADR-681 §2), so the check's client
(`merge.MIGRATION_READS`) has the same permissions and reuses the kept token.
Since ADR-1153 the check opens no client of its own: it reads the files with the gates' client of every merge, whose reads hold `pull_requests` through `merge.MIGRATION_READS` (`merge.gate_reads`), and auto-merge with its facts client (`automerge.READS`).
Until WP-29c ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), amendment of 2026-12-21) those reads held `pull_requests` through the light-check rule (`merge.LIGHT_READS`), which the pre-check of `github.merge` no longer applies.

Two merges of the platform at once: on a declaring base the executor merges one pull request at a time per
repository and base (`merge.serialised`): an in-process lock first, so a waiting merge holds no store connection, then
a session advisory lock of its store (`merge.TRY_LOCK`, `hashtext('runner.github.merge')` with the repository and the
base), polled.
Each wait is bounded (`LOCK_WAIT_S`, two minutes), then the merge ends with a retryable `timeout`:
nothing about the pull request is wrong, so auto-merge counts no refusal (ADR-695).
A base that changed since the
executor's first read (a retargeted pull request) is `merge_outdated`, with or without the lock.
Only once it holds
the lock does the executor read the gates (head, criteria, verdicts, checks) and the migrations, so neither a verdict
nor a number that arrived while it waited is missed; no store transaction stays open across GitHub's calls.
A failed
unlock closes the connection, which releases the lock, and a failure while the lock is let go after the merge call
does not turn a merge that happened into a failure.
A base without series takes no lock.
The lock lives in the store
of the executor that runs the operation; merges of two executors with separate stores (devices of an organization
until D-538-1) are not serialised against each other.

What remains: GitHub has no merge call that is conditional on the base's tip.
Between the executor's read and the
merge call (one request, for a company account's App a few more: `_app_widens` reads the base and compares) a merge by
another path - GitHub's page, or an executor with another store - can still land.
The window shrinks from the time
between two polls of the status to the time of those requests.

The merge call's own token never holds what the gates read: it runs under the lock, inside the gates' reading scope,
and its clients are opened outside that scope (`merge._own_permissions`), so a company App's widened token holds only
`contents` and `workflows` (ADR-681 §2).

### 2. Merges on GitHub's page

`github.merge` guards only merges through the platform.
A merge on GitHub's page is guarded only by a required check.
The fast one exists: `agent/migrations` (ADR-386 §2) is a commit status of the CI controller, computed from names
without a VM and without a GitHub Actions runner, so it never waits in the queue of the Actions runs.
A GitHub Actions
job (for example `check_migrations.py` on `refs/pull/<n>/merge`, or a `merge_group` run of a merge queue) would wait in
that queue and was therefore not chosen.

For it to guard, three things are needed that no pull request can do:

1. the CI controller posts it for this repository again (on 2026-12-09 the head of this pull request carried no
   `agent/migrations` status);
2. `agent/migrations` is a required status check of `develop` (a setting of the repository; not taken, see D-855-1);
3. "Require branches to be up to date before merging", or the controller's poll after every push to develop: without
   either, a status computed before another merge stays green for up to one poll.

### 3. Decision D-855-1 (answered 2026-12-21)

Whether `agent/migrations` becomes a required check of `develop`, with or without "up to date before merging" (which
makes every open pull request merge develop in after each merge), is the owner's decision.
Until it is taken, merges on
GitHub's page are checked only after the fact, by the static job on the push to develop.
Answered by the owner's order of 2026-12-21 ([ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), correction): `agent/migrations` stays unrequired there.
Its amendment of 2026-12-27 changes nothing here: the ruleset of `develop` requires the light checks, not `agent/migrations`.

## Consequences

- A task, an orchestrator or auto-merge can no longer merge a pull request whose migration number develop already has,
  that doubles one, leaves a gap or changes a merged migration; the refusal names the number to take.
- Merges of one executor onto the same declaring base run one after the other, from the gates through the merge
  call; the running one holds one store connection for that time, a waiting one none, and a wait of more than two
  minutes ends retryable.
- A declaring base costs a merge two to four more `GET`s (declaration, the pull request's files, one listing per
  series; through the response cache, ADR-370) and, for a company account's App without a gate that reads the pull
  request, one more token.
- The duplicates already on develop (hub 0100, 0101) are not repaired by this change: that is a repair of ADR-504 §7.

## Addendum 2026-12-26: The hub judges the migrations itself

The hub's merge executor (ADR-1688) reads the fact `migrations` of the head, and until this day that fact was only the commit status `agent/migrations`.
Only the CI controller of a device writes that status, so a pull request with a migration waited for ever where none did: DFXswiss/agent#2735 was merged by hand for that reason.
The owner's order: the hub judges the migrations itself, or whoever should set the status does so again; the check is never dropped.

- The hub's build of the facts judges the changed files against the tip of the base with the rules of the status (`agent_hub.automerge.rules.migrations.judged`); a parity test holds it to `migration_numbers.assess`.
- A status that is there and not `success` decides as before, and a green one passes only together with the hub's judgement, since it may be older than the base's tip.
- A judgement that cannot read holds the head until the next build; what the hub cannot judge, such as a list of files GitHub cut, keeps the word of the status.
- The tie-break between open pull requests that add the same ID (ADR-504 §6) stays with the status: the hub merges one after the other and judges the second one again on the base the first one changed.
  Right after its own merge, and before the base takes the next request, the executor marks the other open pull requests of the base as changed, but those whose head changes no migration (`merging.executor._base_moved`): no decision takes their older judgement, however late GitHub's push event comes.
  The build after that asks GitHub for the base's directory and `released.txt` itself, never taking what another build of the same pass read before the merge.
- An entry of the base's directory that misses its name, type or SHA, or one of its tree that misses its path, type or mode, is no complete answer: the judgement holds the head instead of leaving the entry out.
- The hub names no finding, only that the migrations hold the head; `scripts/check_migrations.py` names what the loader refuses, and an edited, renamed or removed migration of the base is restored from the base.
