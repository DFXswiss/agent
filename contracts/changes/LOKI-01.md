# LOKI-01 – contract changes

ADR-027 section 3 (additive). Decision: ADR-440 (sessions query production logs through the platform).

## Credential body (`credentials/loki.json`)
New kind `loki` (`common.json` `credential_kind`), one record per user: `url` (`https` only), `user`, `password` and
the optional release `use {wgs}` (the workgroups whose sessions of the owner's tasks may query the logs).
`api/me-credentials-rotate.request.json`: `records` holds up to 8 records (one per kind).

## Operation `loki.query` (`ops/`)
New type `loki.query` (class `read`, no dedupe): parameters `query`, `since_minutes` or `start` and `end`, `limit`,
`direction`, `step` (the runner adds the rules of the time range); result `{result_type, entries, series, rows_total,
truncated}`; new `$defs` `params_loki_query`, `loki_labels`, `result_loki_query`. `events/objects.json`
`body_operation_params` gains its alternative. No MCP tool: sessions use `request_operation`.

## Audit
Outbox action `loki.read` (detail `{operation_id, owner_id, range_seconds, limit, entries, result}`; never the query,
a label value or a log line).

## Guest
The guest change `LOKI-01` (`src/agent_guest/contract_changes/LOKI-01.json`, ADR-491; the version is derived from the
change files): the contracts the guest bundles change (the operation type). An older guest refuses the type locally (`unknown_type`), as with
`dfx.debug` (0.13.0).
