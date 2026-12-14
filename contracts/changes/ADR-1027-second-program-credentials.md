# ADR-1027 – the second agent program's credentials as owner records under CK

ADR-027 section 3 (additive: every message that was valid stays valid). Decision: the owner decision of 2026-12-14,
recorded in ADR-1027 and ADR-538 by its own pull request: the second agent program runs exactly like the first, and
its credentials are handled exactly like the first program's. Its API key and its subscription login
(`openai_api_key`, `openai_subscription`) become owner credential records sealed under the owner's `CK`, like
`anthropic_api_key` and `claude_subscription`; the hub's access order walks `own` over them like the first program's
own records. The family `google` stays as `ADR-1027-credentials.md` describes it.

## Credential records (`/v1/me/credentials`, `/v1/device/credentials`, 03-api.md sections 4.8 and 6.1)

- `common.json#/$defs/credential_kind` gains `openai_api_key` and `openai_subscription`.
- New bodies `credentials/openai_api_key.json` (`{key}`, as `anthropic_api_key`) and
  `credentials/openai_subscription.json` (`{token, expires_at?}`, the form of the central login result).
- `api/me-credentials-rotate.request.json`: `records` `maxItems` 9 -> 11 (one record of each kind,
  `agent_hub.credentials.routes.ROTATION_RECORDS`).
- Audit `credential.put` and `credential.delete` take the two kinds through `credential_kind` (regenerated
  `agent_hub.audit.detail_schemas`).
- Readers: exactly those of every `CK` record - the owner's browser and agent, the devices eligible for the owner's
  `CK` and, through the platform key, every certified platform device. They get the change notice and the
  `credentials` hint like for every other kind. Nothing else widens.

## The central store (`/v1/me/model-credentials`, `/v1/device/model-credentials`)

- `common.json#/$defs/model_credential_kind` keeps its four values (a row of the family `openai` written before stays
  valid and is listed); its description says that `PUT /v1/me/model-credentials/{openai_api_key|openai_subscription}`
  is now `404 not_found` (`agent_hub.model_credentials.store.WRITE_KINDS`). A row kept there is listed, removable and
  readable by a central executor it is sealed to; it counts for no access.
- `owner_decision_open` covers only the subscription of `google` (`common.json` error description,
  `objects.json` `held`); the published row of `codex-app-server/openai/subscription` has `held: null` and
  `relayed: false` (`agent_hub.agents.combinations.RELAYED_FAMILIES` is `{google}`).
- `api/org-models.response.json`: a model of the family `openai` names the caller's own `api_key` and
  `subscription` records under `CK` as its accesses.

## Rules without a contract change

- Hub migration `20261214065326_second_program_credentials`: the change notices (`hub.credential_notice`) take the
  two kinds. `hub.credential` names no kind in a CHECK. `hub.central_credential` is not changed and nothing is deleted.
- The access order (`agent_hub.models.access`): a task pinned to the family `openai` walks its one own step of the
  pinned kind (`program_step`): no record - `combination_unavailable` detail `credential`; a record the device cannot
  open - tried again after `RECHECK`; else the order names the pinned kind from the own record (`own`). The central
  relay is no condition: it serves such a session only while a central executor serves it online, as it does for the
  first program (`agent_hub.central.relay`).
- The agent tool: `credentials set-api-key --family openai` and `credentials set-subscription --family openai`.
- The web client: the second program's API key and subscription login in the list and flow of the credentials
  section (`ApiKey.tsx`, `ProgramSubscription.tsx`); "Model access" keeps the parts of `google` and shows a kept row of
  `openai` only as removable.

## Compatibility

Hub first. An older runner skips a record kind it does not know (its closed list); an older web client lists such a
record as one it cannot open. Provisioning of the records on the runner and in the guest is a separate change.
