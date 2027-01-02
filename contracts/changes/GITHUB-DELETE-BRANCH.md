# GITHUB-DELETE-BRANCH – a session deletes a branch

Contract change of pull request #5610 (ADR-027 section 3): the operation type `github.delete_branch` deletes a branch of a repository while its head is the commit the session names.
No feature switch, no new route of the hub and no migration.

## Added

- Contract: `ops/github.delete_branch.params.json`, `ops/github.delete_branch.result.json`, `ops/objects.json`, `ops/INDEX.json`, `ops/classes.json`, `events/objects.json`
  - Added: the operation type `github.delete_branch` of the class `write`, with the rights of `github.push` and `github.create_branch`, without dedupe fields.
  - Params: `{repo, branch, expected_sha, github_identity?}`; `expected_sha` is required, the full commit the branch must stand at.
  - Result: `{branch, sha, pull_requests}`; `sha` is the commit the branch stood at, with which `github.create_branch` restores it, and `pull_requests` the numbers of the repository's open pull requests that had the branch as their head, which GitHub closes, or as their base (the first 100 of each, at most 100 together).
    The pull requests another repository has open from the branch, the upstream of a fork, stay unnamed.
  - Errors, all of the existing codes: `not_found` for a missing branch; `non_fast_forward` with a message that begins `head_changed:` and names the head found, for another head;
    `upstream_error`, non-retryable, with GitHub's own reason unchanged for what GitHub refuses; `upstream_error`, retryable, for an unreachable GitHub, a `429`, a `5xx` or a deletion GitHub did not answer while the branch is still there.
    A deletion that took effect while its attempt ended retryable is a success of the operation's next attempt, with the pull requests read before, and never `not_found`.
  - A branch is never deleted without a comparison of its head made at GitHub itself: the one request that deletes names `expected_sha` as the commit GitHub must find.

## Changed

- Contract: `ops/objects.json#/$defs/result`
  - The results an operation may end with gain the one of `github.delete_branch`.
  - A guest of an older golden does not know the type and requests none, so it meets no such result.

## Data

- None: the class `write` gives the type to every role that holds the class, and no table changes.

## Fixtures

- `ops/github.delete_branch.params/`: `valid/basic.json`, `valid/with-identity.json`, `invalid/missing-expected-sha.json`, `invalid/short-expected-sha.json`.
- `ops/github.delete_branch.result/`: `valid/basic.json`, `valid/open-pull-request.json`, `invalid/missing-sha.json`.
