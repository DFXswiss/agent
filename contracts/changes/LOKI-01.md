# LOKI-01 – contract changes

ADR-027 section 3 (additive).
Decision: ADR-775 (sessions read production logs through the hub).

## Operation `loki.query` (`ops/`)
New type `loki.query` (class `read`, no dedupe): parameters `query`, `since_minutes` or `start` and `end`, `limit`,
`direction`, `step` (the runner and the hub add the rules of the time range); result `{result_type, entries, series,
rows_total, truncated}`; new `$defs` `params_loki_query`, `loki_labels`, `result_loki_query`.
`events/objects.json`
`body_operation_params` gains its alternative.
No MCP tool: sessions use `request_operation`.

## API (`api/`)
- `POST /v1/device/loki/query` (`device:session`): the device asks the hub to run one attempt of a session's
  `loki.query`; the answer is the result or the failure (`device-loki-query.*`).
- `GET` / `PUT /v1/workgroups/{wg}/logs` (`wg:read` / `org:admin`): the release of a workgroup for production logs and
  the record of its log queries (`workgroup-logs.*`, `workgroup-logs-put.*`); read resource `workgroup.logs`.
- `GET /v1/device/state`: a session entry gains `logs_read` (boolean, only when true): the hub ran a log query for a
  session of the task that answered or has not finished, so no session of the task leaves the permitted provider
  families (Anthropic only until 2026-12-23); an older runner ignores it and keeps its local mark only.
  Text only, 2026-12-23 (ADR-775 section 3 as amended on 2026-12-23, the second program's family is a permitted
  provider family): the descriptions of `logs_read` of `api/device-state.response.json` and of the reason `logs_read`
  of `access_refused` (`outbox/objects.json`) name the permitted provider families instead of Anthropic; the form of
  every field and the enums are unchanged.

## Audit
Hub actions `loki.read` (detail `{operation_id, owner_id, attempt, outcome, range_start?, range_end?, range_seconds?,
limit?, direction?, entries?, logql_sha256?}`; never the query text, a label value or a log line) and `logs.release`
(`{enabled}`), and the read `read.workgroup.logs`.

## Guest
The guest change `LOKI-01` (`src/agent_guest/contract_changes/LOKI-01.json`, ADR-491; the version is derived from the
change files): the contracts the guest bundles change (the operation type).
An older guest refuses the type locally
(`unknown_type`), as with `dfx.debug` (0.13.0).
