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
   **and** the policy of the workgroup or organization allows unsigned commits (default: not allowed). The refusal
   names the reason and the identity to use. The default identity prefers one with a signing key that may write to the
   target repository.
2. `github.list_identities` lists every identity usable for the task at the time of the call.
3. The push result names GitHub's `verification` (`verified`, `reason`) of each new commit, and a small read operation
   returns per-commit `sha` and `verification` of a pull request.
4. The `received` delay of commit operations with the signing identity: cause and measurements.
5. The harness rules: commits must be verified; check `verification` after each push.

The sections below are filled in as each part is completed.
