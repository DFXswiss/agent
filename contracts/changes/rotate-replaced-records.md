# rotate-replaced-records – contract changes

ADR-027 section 3 (additive).
Owning document: 03-api.md section 4.8 (`POST /v1/me/credentials/rotate`).

- `api/me-credentials-rotate.request.json`: optional `replaced`, `[{id, sig}]`, the signature of each stored record the
  caller opened.
  A record deleted and created again meanwhile has the same ID and may have the same version: another
  signature is `409 version_conflict`, and nothing changes.
  So is a named record that was stored again under another ID.
  A record `replaced` does not name is compared by its version alone, as before.
- A hub from before the field refuses it with `request_invalid` at the whole body; the web app and the agent tool then
  ask once more without it, so that a lost device never keeps the key.
- Fixtures: `api/me-credentials-rotate.request/valid/replaced.json` and
  `api/me-credentials-rotate.request/invalid/replaced-without-signature.json`.
