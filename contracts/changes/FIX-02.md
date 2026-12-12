# FIX-02 – contract changes

ADR-027 section 3 (additive).
Decisions: [docs/platform/decisions/FIX-02.md](../../docs/platform/decisions/FIX-02.md).

## Guest `files/export` (`guest/session-files-export.*`)
- Request: new optional `known`, at most 100 000 keys `^[0-9a-f]{32}$` (the first 32 hex digits of SHA-256 over the
  file's path, NUL and its `sha256_hex`).
  The route takes a body of up to 4 MiB.
- Manifest: new `omitted` (sorted paths), present exactly when the request named `known`: files listed in `files`
  whose content the archive leaves out because their key was known.

## Operation `github.comment` (`ops/objects.json`)
- Parameters: new optional `a38_review` (boolean): post only when the A38 guard would count the comment, else
  `params_invalid` with the guard's reasons.
- Result: new optional `a38 {run, head, signal?, timings_ms {queued, account, check, post, total}}`; new `$defs`
  `duration_ms`.

## Operation `github.rebase` (`ops/`)
New type `github.rebase` (class `write`, head-changing, no dedupe): parameters `repo`, `branch`, `onto`, `upstream`,
`expected_sha`; result `{branch, onto, upstream, old_sha, new_sha, base_sha, commits, up_to_date, url}`; new `$defs`
`params_github_rebase`, `result_github_rebase`.
`events/objects.json` `body_operation_params` gains its alternative.

## Guest journal `session.state` (`guest/journal/record.json`)
- New optional `stop_error` of the state change, only with `idle` after Claude Code's `StopFailure`: the error class
  (`rate_limit`, `overloaded`, `server_error`, `authentication_failed`, `billing_error`, `invalid_request`,
  `model_not_found`, `max_output_tokens`, `unknown`).
  The runner continues a turn ended by `rate_limit`, `overloaded`
  or `server_error` (`model.retry`); an older runner ignores the field.

## Guest
Version 0.12.0: the contracts the guest bundles change.
The runner sends `known` only to guests from 0.12.0
(`guest_features.KNOWN_EXPORT`); an older guest cannot request `a38_review` (its bundled contracts refuse the
parameter), so it never receives the new result field.

Version 0.18.0: the bundled `ops/objects.json` gains `github.rebase`.
An older guest refuses the type locally, as with
`dfx.debug` (0.13.0).
