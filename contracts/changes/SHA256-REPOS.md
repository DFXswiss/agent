# SHA-256 repositories – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid). A repository created with
`git init --object-format=sha256` names every object with 64 lower-case hex digits; GitHub answers those IDs for it.
The platform accepts them wherever a full object ID is expected, exactly as the 40 digits of a SHA-1 repository.

## Operations

Producer: the session (parameters) and the runner (results); consumers: the hub and the runner.

- `ops/objects.json#/$defs/sha`: a full object ID is `^(?:[0-9a-f]{40}|[0-9a-f]{64})$` (was 40 digits only). Every
  parameter and result that refers to it accepts both lengths: `github.push` `commit_sha`, `github.merge` and
  `review.verdict` `head_sha`, and the results of `github.checkout`, `github.create_branch`, `github.commit`,
  `github.push`, `github.rebase`, `github.bundle`, `github.merge_base`, `github.get_pull_request` and the others. 39,
  41 to 63 and 65 digits and upper-case digits stay refused.
- `ops/rules.json#/ref`: `sha_pattern` is `^[0-9a-f]{7,64}$` (was 7-40): an abbreviation of 7 or more digits, or a
  full ID of either format. A new valid example has 64 digits.

## Device requests

- `requests/github.pull_status`: `head_sha` takes the same `sha` definition, so the head of a pull request of a
  SHA-256 repository is shown like any other (`agent_platform.pullstate`, the web client's `pulls/checks.ts`).

Roll-out: the hub first (it then accepts 64-digit parameters and results); a runner of this change sends them only
for SHA-256 repositories, which an older runner could not work on at all. An older runner keeps sending 40 digits.

No guest contract changes: the guest version stays. The guest's import of changes (`files/import?changes=true`) still
names SHA-1 blobs only; for a SHA-256 repository it refuses the request (`request_invalid`) and the runner imports the
whole tree instead (`checkout.CHANGES_REFUSALS`).
