# FIX-03 – contract changes

ADR-027 section 3 (additive).
Decisions: [docs/platform/decisions/FIX-03.md](../../docs/platform/decisions/FIX-03.md).

## Event `settings.workgroup` (`events/objects.json`)
- New optional `unsigned_commits` (boolean, default false): `github.commit` may leave a commit unsigned when the
  request asks `signing: "none"`.
  Without it every commit of a task is signed or refused.

## Operation `github.commit` (`ops/objects.json`)
- `signing`: same values; the description now says what the runner does: `key` is the default and a commit that
  cannot be signed is refused `identity_unavailable`; `none` is `identity_forbidden` unless the workgroup allows
  unsigned commits.

## Operation `github.push` (`ops/objects.json`)
- Result: new optional `commits` (at most 100), each `commit_verification` `{sha, verification {verified, reason}}`;
  new `$defs` `commit_verification`.

## Operation `github.rebase` (`ops/objects.json`)
- Result: new optional `written` (1-100 `commit_verification`), present when the branch was moved.

## Operation `github.list_identities` (`ops/objects.json`)
- `signing` of an identity: now true also when a record of the same GitHub account holds the key that signs its
  commits (FIX-02).
  Shape unchanged.

## Operation `github.list_commits` (`ops/`)
New type `github.list_commits` (class `read`, no dedupe): parameters `repo`, `number`, `github_identity`; result
`{commits: [commit_verification], truncated}`; new `$defs` `params_github_list_commits`, `result_github_list_commits`.
`events/objects.json` `body_operation_params` gains its alternative.

## Guest
The guest change `FIX-03` (`src/agent_guest/contract_changes/FIX-03.json`, ADR-491; the version is derived from the
change files): the bundled `ops/objects.json` gains `github.list_commits` (an older guest refuses the type locally, as
with `github.rebase` in 0.18.0) and the new result fields.
A guest validates its answers against its bundled
contracts, so the runner leaves `commits` (the list of `github.push`) and `written` out of the answers to a guest
without that change (`guest_features.VERIFICATION = Change("FIX-03")`, `without_verification`).
