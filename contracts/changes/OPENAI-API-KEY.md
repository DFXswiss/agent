# OPENAI-API-KEY – personal OpenAI API-key credential

Additive contract change (ADR-027 section 3). The personal credential pipeline accepts an `openai_api_key` record
with the same `{key}` body and limits as `anthropic_api_key`, and `credential.check` accepts that kind. The check is
performed by the selected execution device against OpenAI's fixed model-list endpoint; this change adds neither a
Codex runtime selection nor a hosted login.

- `common.json`: `openai_api_key` in `credential_kind`.
- `credentials/openai_api_key.json`: encrypted body `{key}`.
- `requests/credential.check.request.json`: `openai_api_key` can be checked.
- Runner feature `credential.openai`: only a positively advertising device receives OpenAI-only credential-change
  notices and is offered for the check; omitted features remain incompatible during a mixed-version rollout.
- `api/me-devices.response.json`: up to 25 feature tokens fit, including every token the latest runner can announce.
- `api/me-credentials-list.response.json` and `api/me-credentials-rotate.request.json`: the bound from
  `ROTATE-KINDS` grows to nine, one primary record for each credential kind after `cloudflare_pages` and
  `openai_api_key` are both included.
- The `ROTATE-KINDS` fixtures grow to nine records for the valid every-kind request and ten records for the invalid
  too-many-records request.
