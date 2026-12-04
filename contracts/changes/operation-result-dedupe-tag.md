# Dedupe tag in the operation result

Additive change; an older runner refuses a result body with the new field (`result_invalid`), so such a result is not
an original for its duplicates there, and its duplicates answer `pending` with `duplicate_of`.

- `events/objects.json` `body_operation_result`: optional `dedupe_tag` (`common.json#/$defs/b64u_32`) in both
  alternatives: the tag of the operation's dedupe slot (04-crypto.md section 4.10) when its registration had one. A
  runner takes an original's result for a duplicate only when the original carries the duplicate's own tag (03-api.md
  section 9 "Result delivery"; 05-runner.md section 12 step 6).
