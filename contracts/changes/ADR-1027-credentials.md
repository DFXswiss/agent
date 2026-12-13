# ADR-1027 – contract changes of the model-access records

ADR-027 section 3 (additive: every message that was valid stays valid).
Decision: ADR-1027 (agent programs, provider
families and access kinds) with ADR-538 sections 1 to 4 (rule E-62) and owner decision 1 of 2026-12-12: the keys and
logins of the provider families `openai` and `google` never go through a runner device.
The runner never opens,
checks, stores or provisions them; they are sealed only to the central executor and carried by the central model relay
of ADR-538 section 3.

## The records (`/v1/me/model-credentials`, `/v1/device/model-credentials`, 03-api.md section 4.8a)

Producer: the web client and the agent tool (the owner), a central executor (the result of a subscription login);
consumer: the hub, the owner's clients (metadata only) and the central executors.

- New `common.json#/$defs/model_credential_kind`: `openai_api_key`, `openai_subscription`, `google_api_key`,
  `google_subscription`.
  It is no `credential_kind`: these kinds are never records of `/v1/me/credentials`, never sealed
  under the owner's `CK` and never named in a change notice.
- New `common.json#/$defs/central_credential_record`: `{header, ct, sig}` with the header `{v: 1, alg:
  "HPKE-A256GCM-HKDF", id, owner, kind, version, author, ts, recipients, salt, nonce}`; `recipients` 1 to 16 entries
  `{device, key}` sorted by device, `key = HPKE_seal(kem_device, info = P || "central-credential-key\0" ||
  canonical({device, id, kind, owner, version}), k)` (80 bytes), `ct = AES-GCM(HKDF(k, salt, P ||
  "central-credential"), body, AAD = canonical(header))`, `sig = Ed25519_author(P || "central-credential-sig\0" ||
  canonical(header) || ct)` (`agent_hub.crypto.central_credential`, the web twin `web/src/core/credentials/central.ts`).
  ADR-538 section 1, "sealed to the central executor" before step P5: one entry per valid central executor.
- `GET /v1/me/model-credentials` (user, read resource `me.model_credentials`): `{credentials, executors}` - the
  metadata of the caller's live records (`id, kind, version, recipients, usable, created_at, updated_at`; `usable`: sealed
  to at least one valid central executor now) and the valid central executors with their X25519 key and central
  certificate (`objects.json#/$defs/central_certificate`); the client verifies each against the verified platform log.
- `PUT /v1/me/model-credentials/{kind}` (user): `{record, expected_version}` -> `{version}`.
  The recipients must be
  exactly the valid central executors: without one `409 conflict` with `detail.reason` `central_unavailable` (nothing is
  stored), another set `recipients_stale`.
  Version rules as for `/v1/me/credentials/{kind}` (`version_conflict`,
  `id_conflict`, the stored ID kept).
- `DELETE /v1/me/model-credentials/{kind}` (user): `{}`; the live record gets `removed_at` and is never deleted (E-66).
- `GET /v1/device/model-credentials/{owner}/{kind}` (device, read resource `device.model_credential`): `{record}` only for
  a valid central executor the record is sealed to; every other device - every runner device - `403 forbidden`.
  The
  central model relay reads the record of a session grant's pinned kind through it.
- `PUT /v1/device/model-credentials/{owner}/{kind}` (device): `{record, expected_version, request_id}` - a valid central
  executor stores the result of the owner's active `model.login` it answers.
- All five listed in `api/INDEX.json` (owner `ADR-1027`, section `4.8a`) and
  `tests/platform/contracts/spec/endpoints-adr1027-credentials.json`; every route belongs to the feature `multi_agent`.
- `common.json#/$defs/error` `detail.reason` gains `central_unavailable` and `recipients_stale`.

## Device requests `model.check` and `model.login`

- `common.json#/$defs/request_kind` gains `model.check` (`{kind}` of the four; answer `done {valid}`) and `model.login`
  (`{kind}` of the two subscription kinds; answers `authorize {url, user_code?}` and `done`), `requests/model.*.json`.
  The
  hub takes either only for a valid central executor (`409 conflict` reason `central_unavailable` without one, `403
  device_not_assigned` for any other device) and serves it only while the device is still one.
- `api/me-devices.request.json` `purpose` gains `model_access`: only central executors that take device requests, the
  first online one preferred, never a runner device.

## Audit actions

- `central_credential.put`, `central_credential.remove` (group `credential`): `{kind, version}`.
- `read.me.model_credentials`, `read.device.model_credential` (group `read`, the empty detail).
- Copies: `agent_hub.audit.actions`, `agent_hub.audit.detail_schemas` (generated), `web/src/core/monitoring/audit.ts`;
  `tests/platform/contracts/test_enums.py` (`ADR1027_AUDIT`).

## Rules without a contract change

- Hub migration `20261212104023_central_credential`: the table `hub.central_credential` (one live row per owner and
  kind, `removed_at` instead of a delete, the writer holds no DELETE right, history without `ct`) and the request kinds.
  No change of `hub.credential_notice`: no notice and no hint names these kinds.

## Compatibility

Hub first, behind `multi_agent`.
Without a valid central executor every write and request is refused and nothing is
stored.
An older runner never sees a record, a notice or a request of these kinds.

## The central executor's side (no contract change)

- `agent_runner.central_models` runs only with `CENTRAL_EXECUTOR=on` (ADR-538 step P2) and refuses on any other device
  before it reads: `records` fetches a record over `GET /v1/device/model-credentials/{owner}/{kind}` and opens it with
  the executor's own X25519 key, `checks` asks the provider (`model.check`), `handlers` (`HANDLERS`, registered by the
  executor's request service, never discovered on a runner device) answers `model.check` and `model.login` and stores a
  login's result sealed to the central executors the executor verified itself.
  The form is copied into
  `agent_runner.crypto.central_credential` (byte copy of `agent_hub.crypto.central_credential`, `ORIGIN.json`).
- The central model relay (ADR-538 section 3) carries a session only on an API key of these families
  (`agent_hub.model_credentials.store.relay_serves`): a subscription login cannot pass the relay without its token
  entering the session's VM, an open point of the owner; until it is decided a session with access kind
  `subscription` of `openai` or `google` fails with `combination_unavailable` detail `relay`.
