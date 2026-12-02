# OPENAI-API-KEY – personal OpenAI API-key credential

Additive contract change (ADR-027 section 3). The personal credential pipeline accepts an `openai_api_key` record
with the same `{key}` body and limits as `anthropic_api_key`, and `credential.check` accepts that kind. The check is
performed by the selected execution device against OpenAI's fixed model-list endpoint; this change adds neither a
Codex runtime selection nor a hosted login.

- `common.json`: `openai_api_key` in `credential_kind`.
- `credentials/openai_api_key.json`: encrypted body `{key}`.
- `requests/credential.check.request.json`: `openai_api_key` can be checked.
- `api/me-credentials-list.response.json`: five primary records fit in the list response.
- `api/me-credentials-rotate.request.json`: six primary records fit in one atomic credential-key rotation.
