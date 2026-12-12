# CHECKPOINT-SIZE – contract changes

Additive.
From about 10:00 UTC on 2026-12-08 the production hub refused up to about 200 checkpoints an hour (203 in
20-21 UTC) above its object limit of 32 MiB (1 603 by 22:16 UTC), each only at the chunk that crossed the limit:
each refusal read in the audit had first stored 15 chunks (30 MiB) that nothing could complete and that waited for
`contexts.expire` (ADR-111, addendum "a refused checkpoint stores nothing").

## Device API
- `api/device-context-chunk-put.request.json`: new optional `size`, the sealed bytes of the whole object (its
  manifest's `size`).
  The hub refuses an object declared above its limit at the first chunk sent, before it stores
  anything of it, with the same `413 quota_exceeded` (scope `object`).
  A chunk without `size` is checked as before.
- `api/device-state.response.json`: new optional section `contexts` `{api, max_object_bytes, log_max_object_bytes}`,
  the hub's limits of one checkpoint and one log.
  A hub that sends it accepts `size`; the runner sends `size` only to
  such a hub, so an older hub (which refuses the unknown field `400 request_invalid`) gets the request it knows.
  An
  older runner reads past the section and sends no `size`.

## Audit
- `audit/session.context_refused.json`: new optional `declared`, the object size the refused chunk declared, so a
  refusal at the first chunk (`used` 0, `requested` one chunk) names why it was refused.

## Fixtures
- `api/device-context-chunk-put.request/{valid/size.json, invalid/size-zero.json, invalid/size-text.json}`,
  `api/device-state.response/{valid/contexts.json, invalid/contexts-api-0.json,
  invalid/contexts-without-log-limit.json}`, `audit/session.context_refused/{valid/declared.json,
  invalid/declared-zero.json}`.
