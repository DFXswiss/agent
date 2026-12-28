# ADR-1027 – the second agent program's credentials as owner records under CK

ADR-027 section 3 (additive: every message that was valid stays valid).
Decision: the owner decision of 2026-12-14,
recorded in ADR-1027 and ADR-538 by its own pull request: the second agent program runs exactly like the first, and
its credentials are handled exactly like the first program's. Its API key and its subscription login
(`openai_api_key`, `openai_subscription`) become owner credential records sealed under the owner's `CK`, like
`anthropic_api_key` and `claude_subscription`; the hub's access order walks `own` over them like the first program's
own records.
The family `google` stays as `ADR-1027-credentials.md` describes it.

## Credential records (`/v1/me/credentials`, `/v1/device/credentials`, 03-api.md sections 4.8 and 6.1)

- `common.json#/$defs/credential_kind` gains `openai_api_key` and `openai_subscription`.
- New bodies `credentials/openai_api_key.json` (`{key}`, as `anthropic_api_key`) and
  `credentials/openai_subscription.json`: a pasted token `{token, expires_at?}`, or the program's device-code login of
  a device `{token, refresh_token, account_id, expires_at, kind: "oauth_login"}` (the runner's side writes it), or -
  after a refused renewal - the same without `token` and `refresh_token` and with `relogin: "renewal_refused"`.
- `api/device-credential-put.request.json`: exactly one of `request_id` and `renewal` (`const true`).
  It is a `oneOf` of two closed objects, each with one of the two fields, as `api/device-operations.request.json`;
  no `not`, which the guest's schema check (`agent_guest.schema`) does not take.
  The runner's side of this decision (pull request #1070) carries the same file byte for byte.
  With `renewal` the device the hub names for the owner in `quota_poll_owners` - the one renewing party, as for the first
  program's further subscriptions (ADR-092 section 2), with the central executors that take the measurement - renews the
  owner's stored `openai_subscription` without a request (since [PR-3394](PR-3394.md) by `agent_hub.credentials.renewal.may_renew`).
  Any other kind or device `403 forbidden`; the measuring device without a stored record `404 not_found`; the record
  checks and `409 version_conflict` as for every device write; both or neither of the two fields `400 request_invalid`
  with the pointer `/renewal`.
- `credentials/openai_subscription.json`: an `anyOf` of two closed objects with the same properties, one requiring
  `token` and one requiring `relogin`.
- `api/device-state.response.json`: `subscriptions.api` 7 announces that renewal.

## Device request `program.login` (new)

- `common.json#/$defs/request_kind` gains `program.login`, with `requests/program.login.request.json`
  (`{kind: "openai_subscription"}`, closed) and `requests/program.login.response.json` (`authorize {url, user_code?}`,
  `done`, `failed`; never a token), with fixtures.
  The hub cannot see the plaintext of a request, which is sealed to the device; a kind of its own names the second
  program's login in the signed header, so the hub routes it without opening it.
  The request header keeps its exact key set.
- It is routed like `claude.login` (the client takes the purpose `subscription_login`: the central executor where one
  exists, else a runner device), and the device stores the login as the owner's `openai_subscription` record under
  `CK` with the request (`PUT /v1/device/credentials/{owner}/openai_subscription`; `CREDENTIAL_KINDS` of
  `program.login` is `openai_subscription` alone).
- `model.login` is unchanged: the login of the held family, central-only and refused at its creation with `409
  combination_unavailable` and `owner_decision_open` until the owner decides (ADR-1027 section 12 b and c), whatever kind
  its sealed body names; `model.check` stays central-only.
- Hub migration `20261214065326_second_program_credentials`: `hub.device_request.kind` takes `program.login`.

## Records and measurement
- Measurement and renewal: an owner whose subscription login is `openai_subscription` gets one measuring device like an
  owner of `claude_subscription` (`agent_hub.usage.polling.SUBSCRIPTION_KINDS`, `quota_poll_owners`), the one renewing
  party of that login.
- `api/me-credentials-rotate.request.json`: `records` `maxItems` 9 -> 11 (one record of each kind,
  `agent_hub.credentials.routes.ROTATION_RECORDS`).
- `api/me-credentials-list.response.json`: `credentials` `maxItems` 9 -> 11 (one primary record of each kind).
- Audit `credential.put` and `credential.delete` take the two kinds through `credential_kind` (regenerated
  `agent_hub.audit.detail_schemas`).
- Readers: exactly those of every `CK` record - the owner's browser and agent, the devices eligible for the owner's
  `CK` and, through the platform key, every certified platform device.
  They get the change notice and the
  `credentials` hint like for every other kind.
  Nothing else widens.

## The central store (`/v1/me/model-credentials`, `/v1/device/model-credentials`)

- `common.json#/$defs/model_credential_kind` keeps its four values (a row of the family `openai` written before stays
  valid and is listed); its description says that `PUT /v1/me/model-credentials/{openai_api_key|openai_subscription}`
  is now `404 not_found` (`agent_hub.model_credentials.store.WRITE_KINDS`).
  A row kept there is listed, removable and
  readable by a central executor it is sealed to; it counts for no access.
- `owner_decision_open` covers only the subscription of `google` (`common.json` error description,
  `objects.json` `held`); the published row of `codex-app-server/openai/subscription` has `held: null` and
  `relayed: false` (`agent_hub.agents.combinations.RELAYED_FAMILIES` is `{google}`).
- `api/org-models.response.json`: a model of the family `openai` names the caller's own `api_key` and
  `subscription` records under `CK` as its accesses.

## Rules without a contract change

- Hub migration `20261214065326_second_program_credentials`: the change notices (`hub.credential_notice`) take the
  two kinds, and the device requests (`hub.device_request`) the kind `program.login`.
  `hub.credential` names no kind in a CHECK.
  `hub.central_credential` is not changed and nothing is deleted.
- The access order (`agent_hub.models.access`): a task pinned to the family `openai` walks its one own step of the
  pinned kind (`program_step`): no record - `combination_unavailable` detail `credential`; a record the device cannot
  open - tried again after `RECHECK`; else the order names the pinned kind from the own record (`own`).
  The central
  relay is no condition: it serves such a session only while a central executor serves it online, as it does for the
  first program (`agent_hub.central.relay`).
- The agent tool: `credentials set-api-key --family openai` and `credentials set-subscription --family openai`.
- The web client: the second program's API key and subscription login in the list and flow of the credentials
  section (`ApiKey.tsx`, `ProgramSubscription.tsx`); "Model access" keeps the parts of `google` and shows a kept row of
  `openai` only as removable.

## The switch `multi_agent`

Everything of this change belongs to the feature `multi_agent` (condition 3 of the owner decision); its state per
environment is in `src/agent_hub/features.json`.
While it is off in the hub's environment, the hub answers the two kinds like an unknown kind (`/v1/me/credentials`
reads and writes and the device read `404 not_found`, the device write and the renewal `403 forbidden`) and
`program.login` like an unknown request kind (`400 header_invalid`).
It elects no measuring device for an owner of the second program's login alone (`quota_poll_owners`, `quota` items)
and announces `subscriptions.api` 6 instead of 7.
The migration and the contracts stay (additive).

## Compatibility

Hub first.
An older runner skips a record kind it does not know (its closed list); an older web client lists such a
record as one it cannot open.
A runner without a handler of `program.login` does not serve it; the runner's side (pull request #1070) adds the
handler.
Provisioning of the records on the runner and in the guest is a separate change.
