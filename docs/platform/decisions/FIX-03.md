# FIX-03 – decisions: a task commit is never silently unsigned

A task committed to a repository with `github.commit` without `github_identity` and without `signing`.
The platform
resolved the person's own primary identity (no signing key), found no key of the same account (FIX-02,
`commit.account_signer`) and created the commit **unsigned**, with no warning in the result.
The same commit with
`signing: "key"` had been refused `identity_unavailable` ("The committer identity holds no signing key"), and
`github.list_identities` did not list the organization's company identity that holds a key until about 25 minutes
later.
Commits with that identity sometimes stayed `received` for about 17 minutes, and the task had no way to read
GitHub's `commit.verification` of the commits it pushed.

Goal: every commit a task makes is signed and verified by GitHub, or the operation fails loudly.
No silent fallback.

## 1. Scope

1. No operation that creates commits (`github.commit`, `github.rebase`, merges and conflict resolutions through
   `github.commit` with `merge: true`) creates an unsigned commit unless the request asks `signing: "none"` explicitly
   **and** the policy of the workgroup allows unsigned commits (default: not allowed).
   The refusal names the reason and
   the identity to use.
   The default identity prefers one with a signing key that may write to the target repository.
2. `github.list_identities` lists every identity usable for the task at the time of the call.
3. The push result names GitHub's `verification` (`verified`, `reason`) of each new commit, and a small read operation
   returns per-commit `sha` and `verification` of a pull request.
4. The `received` delay of commit operations with the signing identity: cause and measurements.
5. The harness rules: commits must be verified; check `verification` after each push.

## 2. Never unsigned (`commit.commit_identity`)

- The default of `signing` is `key`.
  Before, the default was `key` only when a key was found and silently `none`
  otherwise - the defect.
  Now a commit without any key of the committer's GitHub account (its own record's or, FIX-02,
  another record's of the same account) is refused `identity_unavailable` before anything reaches GitHub.
- `signing: "none"` is honoured only while the workgroup's settings allow it: new optional
  `settings.workgroup.unsigned_commits` (default false; agent tool `wg settings --unsigned-commits true|false`; the web
  form keeps a stored value).
  Otherwise `identity_forbidden`.
  A company commit is never unsigned (ADR-113 section 3).
  The policy is per workgroup: the platform has no organization-wide operation policy, and the workgroup settings are
  where the merge criteria (ADR-094) live already.
- Both refusals end with the next step: `github_identity <id> (<login>)` of a record the acting human may act with
  (`own`, or `task_org` enabled for the workgroup) that holds a signing key and whose token may write the repository
  (`identity.keyed_writer`, `identity.may_write`: `GET /repos/{repo}` answers and leaves the push to the token, read
  with the existing `fork.may_push` of the write types; only when no such record exists, one that writes through its
  fork, as the write types decide it with the existing `fork.route` of HOT-33 - `github.commit` and `github.push` with
  that identity then write the fork by themselves; the answers are kept by the client's existing response cache,
  HOT-52, and the account check by its existing per-version memory), or, when there is none, what a person can do.
  A `signing: "none"` refused for a committer whose commits are signed names that instead: commit again without
  `none` (`KEEP_SIGNED`).

  Later change ([ADR-636](../adr/636-the-agent-acts-as-the-agent-of-its-task.md), [KONZEPT E-72](../KONZEPT.md#e-72)):
  the record the next step names is one the task owner may act with (`own` only where the owner released it to the
  workgroup, or `task_org` enabled for it), not one of the acting human.
- Every path that creates a commit of a task goes through this check: `github.commit` (also `merge: true`, the merge
  and conflict resolution of ADR-084, and the empty start commit of `allow_empty`) and `github.rebase` (its pre-check
  calls `commit_identity`; it has no `signing` parameter).
  The **branch keeper** of HOT-43 wrote unsigned merge
  commits on task branches too; this change first signed them through `commit.commit_identity`, but develop's review
  of HOT-43 (ADR-352 amendment of 2026-12-01, merged meanwhile) signs them itself with the key of the round's identity
  and leaves the merge to the session (`behind`) when that identity holds no key.
  That is the same rule - never an
  unsigned commit - so this change keeps no second mechanism for it: the session's own merge then goes through
  `github.commit` with `merge: true`, with the preference of section 3.

**Addendum of 2026-12-05 (ADR-681): a commit of a GitHub App counts as signed.**
A company record in the GitHub App
form holds no signing key: its commits are made through `POST /repos/{r}/git/commits` with an installation token and
without author, committer and signature, and GitHub signs them as `<slug>[bot]` ("signed by GitHub", `verification`
`valid`).
Such a commit is signed in the sense of this decision: `commit.commit_identity` takes the App record as its
own signer (the pre-check data's `signing` is `"github"`, no key of the account is looked for), `signing:"none"` is
`identity_forbidden` as for every company commit, and `github.push` passes GitHub's verification on as before.
The
App record counts as a signer in `identity.keyed` (and so in `own_signs`, `keyed_writer` and `_preferred` below), and
it may write a repository when its installation of that repository grants `contents: write` (`identity.may_write`,
`identity.app_writes`; a repository the App is not installed on is not written).
`github.list_identities` names it
with `signing: true`.

## 3. Preferring an identity that signs (`identity._preferred`)

The resolution order of ADR-078 section 3 gains one step after the defaults and before the human's primary record:
for the types that write a task's branch or open its pull request (`identity.PREFERRING`: commit, push, rebase,
create branch, create pull request, merge base; they name a `repo` - the branch keeper's round names none and keeps the
order of ADR-078, so its rounds cost what they cost before), when the primary record does not sign
(`identity.own_signs`: neither it nor a record of the same account the human may use holds a key whose token is that
account's), the first record the human may act with that holds a key and may write the repository itself is taken -
never one that writes only through its fork: the task's branch and pull request stay in the repository (a session
takes such an identity only by naming it, as the refusal suggests).
So the commits, the push and the pull request of a
task act with one identity.
Reads and comments keep the order of ADR-078 and pay nothing for it.
An
explicit `github_identity`, a session or task choice and a default stay first: a person's choice is never
overridden.
The operator's account (E-06) only stands in for a person without an own account and is never preferred.

## 4. The identity missing from the list at 10:36 (`github.list_identities`)

Cause: the list read an owner's records at the hub only while **nothing** of that owner was cached
(`identities.known`).
The organization had other company records cached, so a record that was not cached yet was not
listed until the owner's `credentials` hint of the desired state reached the device and `identities.refresh` read the
list.
The audit of the workgroup shows the circumstances: the person rotated the workgroup scope at 10:23:04 and
10:24:22 UTC (`log.rotate`, seq 34 and 38) and again at 11:16:08, and chose the identity for a task at 11:36:31
(`task.github_identity`, identity `01a21bae-…`).
The record itself is older than that day (its UUIDv7 time is about
2026-11-27), so it was not new at the hub - it was new to this device's cache.
A record the device cannot open yet
(the wrap of a new `cred` epoch) or not yet enabled for the workgroup is left out as well; both end when the device
receives the key or the enablement, which the next call now sees.
The event bodies are sealed and the device log is
not readable from a task, so which of these held at 10:36 cannot be read back; the fix closes the first, which needs no
outside event to end.

Fix: `github.list_identities` lists the records of the human, the task's organization and the operator's organization
at the hub on **every** call (`identity.keyed(listed=True)`, `identities.sync_owner`: one list request per owner and a
fetch only for a new or changed version).
`signing` of an entry now says whether its commits are signed (own key, or
a key of the same account whose token is that account's at GitHub).
Regression test:
`test_fix03_signed.py::test_the_identity_list_names_a_record_added_after_its_owner_was_cached`.

## 5. Verification after the push

- `github.push`: result `commits` - `{sha, verification {verified, reason}}` of every commit of the task the push
  brought onto the branch, newest first, read with `GET /repos/{r}/commits/{sha}` (answered from the response cache
  once read, HOT-52), at most 100; empty when the branch was at the commit already.
  Addendum of 2026-12-22 (ADR-2032): a push that moves a branch takes each commit its compare lists (up to 250) with
  its verification and parents from that compare and reads only the others; the result is the same.
- `github.rebase`: result `written` with the same entries for the commits it wrote.
- New read type `github.list_commits {repo, number}`: every commit of a pull request with its verification
  (`GET /pulls/{n}/commits`, one request per 100 commits; `truncated` at GitHub's limit of 250).
  A new small type
  rather than `brief` of `github.get_pull_request` (HOT-52): `brief` leaves the commits out, and the commit list is its
  own GitHub list with its own bound.
- A guest validates answers against its bundled contracts: to a guest without the change `FIX-03` (ADR-491) the runner
  leaves `commits` (the list) and `written` out (`guest_features.without_verification`).

## 6. The ~17 minutes in `received`

Measured from the operation list and the audit of the workgroup (2026-12-02, one runner device):

| operations (created) | finished | longest wait |
| --- | --- | --- |
| six commits of six sessions, 11:20:13 - 11:28:16 | all between 11:39:50 and 11:40:09 | 19 min 44 s |
| four commits, 15:13:35 - 15:16:39 | all between 15:18:58 and 15:21:20 | 5 min 44 s |
| five commits, 15:42:51 - 15:44:25 | all between 15:45:14 and 15:45:15 | 2 min 23 s |

- The waits were **before the registration**: the `operation.params` event of the waiting commit
  `01a2367e-0aa2-…` (created 11:22:39) was appended at 11:39:48, its result at 11:39:57; the session's other platform
  reads went on every ~30 s meanwhile.
  So the session, its journal and the hub were not stalled - the operation was in
  the runner's checks (`received`).
- Commits of other sessions on the same device were registered within seconds during the same minutes (e.g.
  11:22:03 -> 11:22:08, 11:27:45 -> 11:27:54), so it was not a device-wide stop either.
- The waits ended together, for operations of different identities (personal and company records).
  The delay is
  therefore not tied to the signing identity; the start commit of this change (signed with a key of the person's own
  account) waited 2 min 7 s like the others around it.
- Shared waits in the commit pre-check are the export slots (`heavy.slot`, 3 per daemon, HOT-43: a workspace export of
  a busy work VM holds one for minutes) and, for a committer without its own key, the hub listings of
  `account_signer`.
  The export slot wait of the commit pre-check was **not logged** (`heavy.slot` was called without a
  log), and the pre-check logged no phase times, so the device log could not say which one it was.

The commits of this change measured it again (operation list of this task):

| commit | requested | finished | wait | files in the commit |
| --- | --- | --- | --- | --- |
| `2cae097` | 15:46:47 | 15:48:54 | 2 min 7 s | 1 |
| `37ecbd6` | 16:51:42 | 17:00:02 | 8 min 20 s | 50, including edits made at about 16:58 during the wait |
| `95edb45` | 17:05:31 | 17:13:29 | 7 min 58 s | 2: the snapshot of `37ecbd6` already held the other two named files |
| `bfdb385` | 17:14:30 | 17:18:06 | 3 min 36 s | 2 |
| `cf0a4b1` | 17:21:09 | 17:22:28 | 1 min 19 s | 1 |

The first commit holds files written while it waited, so its workspace export ran at the **end** of the wait: the
time went before the export - in the identity resolution and commit identity, or in the wait for an export slot.
Commits of other tasks finished in clusters in the same minutes (16:48:58 - 16:49:29, 16:52:14 - 16:52:19).

Changed: the commit pre-check logs its phases as `github.merge_base` does (`merge_base.Progress`, now also usable by
a pre-check with `merge_base.line_writer`: `runner.github commit_phase operation_id= phase=identity|github|export|end
elapsed_ms=`).
The next such delay names its phase.
Develop removed the export slots meanwhile (`heavy.slot`, review
of HOT-43: the walks run in worker threads, `bulkio`), so that shared wait is gone; the slot log this change first
added went with them.
What signing costs: a committer whose record holds a key asks nothing more; a committer without
one looks for a key of its account among the cached records first and lists the owners at the hub only when none
holds one (FIX-02); the preference of section 3 runs only for the writes of a task's branch (never on a round of the
branch keeper) and only while the primary record does not sign, cached records first; the account check (`GET /user`;
for a GitHub App `GET /app` with its JWT, ADR-681) is asked once per record version and `GET /repos` is answered by
the response cache.
A GitHub App's commit costs no key lookup: GitHub signs it; whether the App may
write a repository is decided by its installation of that repository (`contents: write`, `identity.app_writes`,
ADR-681).

## 7. The rules for sessions

`images/harness/RULES.md`: every commit must be signed and verified; a refused commit names the identity to use;
`signing: "none"` only where the workgroup allows it; check `commits[].verification` of every push result, and read
the commits of a pull request with `github.list_commits`.
