# CHECKPOINT-SIZE – contract changes

Additive. On 2026-12-08 the production hub refused about 180 checkpoints an hour above its object limit of 32 MiB,
each only at the chunk that crossed the limit: every refused checkpoint had stored 15 chunks (30 MB) that nothing could
complete and `contexts.expire` removed six hours later - about 5.4 GB an hour written into `hub.context_chunk` and
deleted again (ADR-111, addendum "a refused checkpoint stores nothing").

## Device API
- `api/device-context-chunk-put.request.json`: new optional `size`, the sealed bytes of the whole object (its
  manifest's `size`). The hub refuses an object declared above its limit at the first chunk sent, before it stores
  anything of it, with the same `413 quota_exceeded` (scope `object`) and the same audit row `session.context_refused`.
  A chunk without `size` is checked as before.
- `api/device-state.response.json`: new optional section `contexts` `{api, max_object_bytes, log_max_object_bytes}`,
  the hub's limits of one checkpoint and one log. A hub that sends it accepts `size`; the runner sends `size` only to
  such a hub, so an older hub (which refuses the unknown field `400 request_invalid`) gets the request it knows. An
  older runner reads past the section and sends no `size`.
- Fixtures: `api/device-context-chunk-put.request/{valid/size.json, invalid/size-zero.json, invalid/size-text.json}`,
  `api/device-state.response/{valid/contexts.json, invalid/contexts-api-0.json,
  invalid/contexts-without-log-limit.json}`.
