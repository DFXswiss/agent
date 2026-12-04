# ROTATE-KINDS – contract changes

ADR-027 section 3 (additive). Owning document: 03-api.md section 4.8 (`POST /v1/me/credentials/rotate`).

- `api/me-credentials-rotate.request.json`: `records` `maxItems` 5 -> 7, one primary record of every credential kind
  (`common.json` `credential_kind`; the hub's bound is `agent_hub.credentials.routes.ROTATION_RECORDS`). A rotation
  must hold every primary record of the user, so the bound follows the number of kinds.
- Fixtures: `api/me-credentials-rotate.request/valid/every-kind.json` (seven records) and
  `api/me-credentials-rotate.request/invalid/too-many-records.json` (eight records).
