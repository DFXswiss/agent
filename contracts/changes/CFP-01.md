# CFP-01 – contract changes

ADR-027 section 3 (additive).
Decision: ADR-524 (deployments to Cloudflare Pages through the platform).

## Credential body (`credentials/cloudflare_pages.json`)
New kind `cloudflare_pages` (`common.json` `credential_kind`), one record per user: `api_token`, `account_id` (32 hex
digits), `projects` (1-50 Pages project names) and the optional release `use {wgs}`.
`api/me-credentials-rotate.request.json` `records` and `api/me-credentials-list.response.json` `credentials`:
`maxItems` 7 -> 8, one primary record of every credential kind (ROTATE-KINDS).
Fixtures
`api/me-credentials-rotate.request/valid/every-kind.json` (eight records) and `invalid/too-many-records.json` (nine).

## Operations `cloudflare.pages_deploy` and `cloudflare.pages_rollback` (`ops/`)
New types, class `merge` (`ops/classes.json`), no dedupe: parameters `{project, branch, commit_hash, commit_message,
dir, functions?, digest?, smoke_path?}` and `{project, deployment_id}`; results `{project, branch, environment,
deployment_id, url, address, previous_deployment_id, files, uploaded, bytes, digest, functions, smoke}` and `{project,
deployment_id, previous_deployment_id, url, address, smoke}`; new `$defs` `cloudflare_pages_project`,
`cloudflare_deployment_id`, `cloudflare_url`, `workvm_relative_path`, `cloudflare_smoke`.
`events/objects.json`
`body_operation_params` gains both alternatives.

## Audit
Outbox action `cloudflare.pages` (`audit/cloudflare.pages.json`: `{operation_id, owner_id, kind, project,
commit_hash, deployment_id, previous_deployment_id, digest, smoke, result}`; never the token or the account).

## Guest
The guest validates the new types against its bundled contracts: guest change `CFP-01`.
