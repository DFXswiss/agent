# ADR-538 step P3, part 2 – contract changes (the central model relay)

ADR-027 section 3 (additive: every message that was valid stays valid).
Decision: ADR-538 section 3 and section 3a,
rule E-62; ADR-818 section 9 (the relay executes the hub's order).
Builds on step P3 part 1 (the guest's boot key,
`contracts/changes/ADR-538-P3-boot-key.md`) and step P2 (the central executor).

## Runner -> hub

- Outbox item `relay_key {session_id, boot_key, at}` (`outbox/relay_key.json`): the boot key the session's guest
  reported in its newest start or resume answer, or in a `200 {grant: "stale", boot_key}` answer to a relay
  provisioning.
  Sent by a runner that announces
  `model.relay`.
  The hub keeps the newest per session (`hub.relay_key`).
- Runner feature `model.relay` (header `Agent-Features`).

## Hub -> central executor (`GET /v1/device/state`)

- `central.functions` gains `relay` (feature `central.relay` of a valid central executor).
- `central.relay` (optional; only for a valid central executor that announced `central.relay`):
  `{sessions: [{session_id, device_id, org_id, owner_id, boot_key, family, access, grant_id}]}` - the live sessions
  on platform devices whose runner announced `model.relay` and reported a boot key; `access` the object of
  `sessions[].access`; `grant_id` the newest grant the hub holds for the session's current boot key when this
  executor issued it, null when there is none or its executor is no longer a valid central executor announcing
  `central.relay`.
  A session whose newest grant another valid executor issued is not listed.
  The executor issues a
  grant for a session listed with `grant_id` null or with a grant it does not hold live, and ends its grants of
  sessions no longer listed to it.
  Every live session is listed (no cut).
  While the desired state carries no
  `central.relay.sessions` the executor ends and issues nothing.

## Central executor -> hub

- `POST /v1/device/relay-grants` (`api/device-relay-grants-post.{request,response}.json`):
  `{items: [{session_id, grant_id, boot_key, sealed}]}` -> `{stored: [grant_id], refused: [{grant_id, reason}]}`;
  `reason` `not_central` (no valid central certificate or no feature `central.relay`), `not_listed` (the session is
  not one the hub lists to central executors), `stale_key` (another boot key is the session's current one).
  Stored
  in `hub.relay_grant`, appended, never changed.
- `access_observation` and `access_refused` (ADR-818) are accepted from a valid central executor that announced
  `central.relay` for the sessions whose newest grant it issued, in the form they have.
  For such a session the hub
  takes `access_observation` only from that executor: the same item from the session's own runner is accepted and
  has no effect (it is the relay's answer as the guest saw it, also the relay's own `401` for an ended grant).

## Hub -> runner (`GET /v1/device/state`)

- `sessions[].relay` (optional): `{grant_id, boot_key, sealed}` - the newest grant of the session, sealed to its
  boot key (04-crypto.md section 4.15d), while its executor is valid.
  Only for a runner that announced `model.relay`.

## Runner -> guest (`PUT /v1/sessions/{id}/credential`, 03-api.md section 7.1)

- `guest/session-credential.request.json` gains the relay form: `{relay: {grant_id, sealed}, access, models_allowed,
  provider_allowlist?, budget?}` (`oneOf` with the former form).
  The guest opens `sealed` with its boot key and
  answers `{grant: "opened" | "stale", boot_key}` (`guest/session-credential.response.json`, `anyOf` with the empty
  answer of the former form): `stale` when its boot key does not open the grant (a grant for the key of an earlier
  start of its control process), with the key of the current start; `400 request_invalid` with the pointer
  `/relay/sealed` for a document that names another session or grant or has another form.
  Every guest of this change
  has a boot key (`ControlContext.boot_key`, guest change `ADR-538-P3-boot-key`, on which this change builds).
  Fixtures: `fixtures/guest/session-credential.request/valid/relay.json`,
  `invalid/relay-with-secret.json`; `fixtures/guest/session-credential.response/valid/relay-{opened,stale}.json`.
  Guest change file
  `src/agent_guest/contract_changes/ADR-538-P3-relay.json`; the runner sends the relay form only to a guest with that
  change and a boot key.

## The operator's secrets at the central executor (ADR-538 sections 2 and 5)

- `POST /v1/platform/central-secrets` (root, `api/platform-central-secrets-post.{request,response}.json`): items
  `{id, version, kind, name, created_at, device, sealed, sig}` (04-crypto.md section 4.15e) -> `{results: [{id,
  device, version, result}]}` with `result` `stored`, `kept`, `not_central`, `stale` or `conflict`.
  Hub migration
  `20261212130514_central_secrets` (`hub.central_secret`, appended, never changed).
- `GET /v1/platform/central-secrets` (root, read `platform.central_secrets`): the newest version of every secret,
  metadata only (`{secrets: [{id, kind, name, version, devices}]}`).
- `GET /v1/device/central-secrets` (read `device.central_secrets`): the items of the newest version of every secret
  sealed to the asking device, only for a valid central executor that announced `central.secrets`; else empty.
- `central.functions` gains `secrets` (feature `central.secrets`, announced with `central.relay` only by an
  installation that can serve them - `RELAY_URL` and `RELAY_LISTEN` set, `sync.ws.RELAY_FEATURES` - and used by the
  hub only for a device a valid central certificate names), named only while such an executor is online and holds
  the newest version of both the platform key and the management key: a runner device of the platform stops issuing DFX keys (`dfx_key_state
  {issuer: false}`) and measuring the platform key's spend while it is named.
- `api/me-devices.response.json`: `features` of a device takes up to 40 tokens (before 32;
  `agent_hub.device.features.MAX_FEATURES`): a fully set up central executor with the relay's settings announces 34
  (the two `sync.ws.CENTRAL_FEATURES` and the two `sync.ws.RELAY_FEATURES` among them).
- Audit actions `read.platform.central_secrets`, `read.device.central_secrets` (group `read`, empty detail).
- Operator command `agent-hub platform secret --kind platform-key|management-key|pool [--name LABEL --owner USER]
  (--file PATH | --remove)`.

## Compatibility

Hub first.
An older runner never announces `model.relay` and keeps its provisioning; an older central executor
never announces `central.relay`, and the hub then names no `relay` function and lists no grant, so nothing changes.
A
guest without the change keeps the former provisioning until its VM is replaced (the minimum guest stand, 05-runner.md
section 3.9).
