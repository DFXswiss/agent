# FIX-03 – decisions: a task commit is never silently unsigned

A task committed to a repository with `github.commit` without `github_identity` and without `signing`. The platform
resolved the person's own primary identity (no signing key), found no key of the same account (FIX-02,
`commit.account_signer`) and created the commit **unsigned**, with no warning in the result. The same commit with
`signing: "key"` had been refused `identity_unavailable` ("The committer identity holds no signing key"), and
`github.list_identities` did not list the organization's company identity that holds a key until about 25 minutes
later. Commits with that identity sometimes stayed `received` for about 17 minutes, and the task had no way to read
GitHub's `commit.verification` of the commits it pushed.

Goal: every commit a task makes is signed and verified by GitHub, or the operation fails loudly. No silent fallback.

## 1. Scope

1. No operation that creates commits (`github.commit`, `github.rebase`, merges and conflict resolutions through
   `github.commit` with `merge: true`) creates an unsigned commit unless the request asks `signing: "none"` explicitly
   **and** the policy of the workgroup allows unsigned commits (default: not allowed). The refusal names the reason and
   the identity to use. The default identity prefers one with a signing key that may write to the target repository.
2. `github.list_identities` lists every identity usable for the task at the time of the call.
3. The push result names GitHub's `verification` (`verified`, `reason`) of each new commit, and a small read operation
   returns per-commit `sha` and `verification` of a pull request.
4. The `received` delay of commit operations with the signing identity: cause and measurements.
5. The harness rules: commits must be verified; check `verification` after each push.

## 2. Never unsigned (`commit.commit_identity`)

- The default of `signing` is `key`. Before, the default was `key` only when a key was found and silently `none`
  otherwise - the defect. Now a commit without any key of the committer's GitHub account (its own record's or, FIX-02,
  another record's of the same account) is refused `identity_unavailable` before anything reaches GitHub.
- `signing: "none"` is honoured only while the workgroup's settings allow it: new optional
  `settings.workgroup.unsigned_commits` (default false; agent tool `wg settings --unsigned-commits true|false`; the web
  form keeps a stored value). Otherwise `identity_forbidden`. A company commit is never unsigned (ADR-113 section 3).
  The policy is per workgroup: the platform has no organization-wide operation policy, and the workgroup settings are
  where the merge criteria (ADR-094) live already.
- Both refusals end with the next step: `github_identity <id> (<login>)` of a record the acting human may act with
  (`own`, or `task_org` enabled for the workgroup) that holds a signing key and whose token may write the repository
  (`identity.keyed_writer`, `identity.may_write`: `GET /repos/{repo}` answers and leaves the push to the token, read
  with the existing `fork.may_push` of the write types; kept 5 minutes per record version and repository), or, when
  there is none, what a person can do.
- Every operation that creates commits goes through this check: `github.commit` (also `merge: true`, the merge and
  conflict resolution of ADR-084) and `github.rebase` (its pre-check calls `commit_identity`; it has no `signing`
  parameter). The empty start commit of the open `allow_empty` change goes through `github.commit` as well, so it is
  covered once it is merged; nothing of it is duplicated here.

## 3. Preferring an identity that signs (`identity._preferred`)

The resolution order of ADR-078 section 3 gains one step after the defaults and before the human's primary record:
when the operation names a repository and the primary record does not sign (`identity.own_signs`: neither it nor a
record of the same account the human may use holds a key), the first record the human may act with that holds a key
and may write the repository is taken. An explicit `github_identity`, a session or task choice and a default stay
first: a person's choice is never overridden. The operator's account (E-06) only stands in for a person without an
own account and is never preferred.

## 4. The identity missing from the list at 10:36 (`github.list_identities`)

Cause: the list read an owner's records at the hub only while **nothing** of that owner was cached
(`identities.known`). The organization had other company records cached, so a record that was not cached yet was not
listed until the owner's `credentials` hint of the desired state reached the device and `identities.refresh` read the
list. The audit of the workgroup shows the circumstances: the person rotated the workgroup scope at 10:23:04 and
10:24:22 UTC (`log.rotate`, seq 34 and 38) and again at 11:16:08, and chose the identity for a task at 11:36:31
(`task.github_identity`, identity `01a21bae-…`). The record itself is older than that day (its UUIDv7 time is about
2026-11-27), so it was not new at the hub - it was new to this device's cache. A record the device cannot open yet
(the wrap of a new `cred` epoch) or not yet enabled for the workgroup is left out as well; both end when the device
receives the key or the enablement, which the next call now sees. The event bodies are sealed and the device log is
not readable from a task, so which of these held at 10:36 cannot be read back; the fix closes the first, which needs no
outside event to end.

Fix: `github.list_identities` lists the records of the human, the task's organization and the operator's organization
at the hub on **every** call (`identity.keyed(listed=True)`, `identities.sync_owner`: one list request per owner and a
fetch only for a new or changed version). `signing` of an entry now says whether its commits are signed (own key, or
a key of the same account whose token is that account's at GitHub). Regression test:
`test_fix03_signed.py::test_the_identity_list_names_a_record_added_after_its_owner_was_cached`.

## 5. Verification after the push

- `github.push`: result `commits` - `{sha, verification {verified, reason}}` of every commit of the task the push
  brought onto the branch, newest first, read with `GET /repos/{r}/commits/{sha}` (answered from the response cache
  once read, HOT-52), at most 100; empty when the branch was at the commit already.
- `github.rebase`: result `written` with the same entries for the commits it wrote.
- New read type `github.list_commits {repo, number}`: every commit of a pull request with its verification
  (`GET /pulls/{n}/commits`, one request per 100 commits; `truncated` at GitHub's limit of 250). A new small type
  rather than `brief` of `github.get_pull_request`: the `brief` change is still open, and the commit list is its own
  GitHub list with its own bound.
- A guest validates answers against its bundled contracts: before guest 0.27.0 the runner leaves `commits` (the list)
  and `written` out (`guest_features.without_verification`).

## 6. The ~17 minutes in `received`

Measured from the operation list and the audit of the workgroup (2026-12-02, one runner device):

| operations (created) | finished | longest wait |
| --- | --- | --- |
| six commits of six sessions, 11:20:13 - 11:28:16 | all between 11:39:50 and 11:40:09 | 19 min 44 s |
| four commits, 15:13:35 - 15:16:39 | all between 15:18:58 and 15:21:20 | 5 min 44 s |
| five commits, 15:42:51 - 15:44:25 | all between 15:45:14 and 15:45:15 | 2 min 23 s |

- The waits were **before the registration**: the `operation.params` event of the waiting commit
  `01a2367e-0aa2-…` (created 11:22:39) was appended at 11:39:48, its result at 11:39:57; the session's other platform
  reads went on every ~30 s meanwhile. So the session, its journal and the hub were not stalled - the operation was in
  the runner's checks (`received`).
- Commits of other sessions on the same device were registered within seconds during the same minutes (e.g.
  11:22:03 -> 11:22:08, 11:27:45 -> 11:27:54), so it was not a device-wide stop either.
- The waits ended together, for operations of different identities (personal and company records). The delay is
  therefore not tied to the signing identity; the start commit of this change (company identity) waited 2 min 7 s in
  the 15:45 cluster like the others.
- Shared waits in the commit pre-check are the export slots (`heavy.slot`, 3 per daemon, HOT-43: a workspace export of
  a busy work VM holds one for minutes) and, for a committer without its own key, the hub listings of
  `account_signer`. The export slot wait of the commit pre-check was **not logged** (`heavy.slot` was called without a
  log), and the pre-check logged no phase times, so the device log could not say which one it was.

Changed: the commit pre-check logs `runner.github commit_check operation_id= identity_ms= github_ms= export_ms=
total_ms=` for every commit, and the export slot waits of `github.commit` and `github.merge_base` log
`runner.github heavy_wait what= waited_ms=` (`heavy.line_writer`). The next such delay names its phase. Signing itself
adds no wait: a commit whose committer holds a key never lists at the hub, and the identity check (`GET /user`) is
asked once per record version.

## 7. The rules for sessions

`images/harness/RULES.md`: every commit must be signed and verified; a refused commit names the identity to use;
`signing: "none"` only where the workgroup allows it; check `commits[].verification` of every push result, and read
the commits of a pull request with `github.list_commits`.
