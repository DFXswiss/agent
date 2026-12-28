# SUBSCRIPTION-ADDRESS-REQUIRED – a subscription is stored only with its address

Contract change (ADR-027 section 3) of [ADR-1892](../../docs/platform/adr/1892-subscriptions-owned-by-an-organization.md) section 6e.

## Objects (`api/objects.json`)

- New `owner_subscription_address`: `{epoch, sealed}`, `sealed` the base64url text of exactly 496 characters, sealed under the owner's credential key of `epoch` (`docs/platform/spec/04-crypto.md` section 4.4d).
- `subscription_address` loses `missing`: it is `{sealed: sealed_subscription_address}`; a row without a stored address is not in the answer.
- `written_subscription_address.sealed` is never null.

## Writes

These requests take `address` (`owner_subscription_address`) and `addresses` (at most 50 `sealed_subscription_address`, each organization once):

- `PUT /v1/subscriptions/{id}` and `PUT /v1/me/credentials/{claude_subscription|openai_subscription}`;
- `PUT /v1/device/subscriptions/{id}` and `PUT /v1/device/credentials/{owner}/{claude_subscription|openai_subscription}`;
- `PUT /v1/orgs/{org}/subscription-transfers/{job}/items/{id}`.

`address` is required for a new record, for a login (`request_id`), for an upload of the user's own record and for a transfer; `epoch` is the epoch of the record in the same request.
`addresses` must name the owning organization of an organization's new, logged in or moved record and every organization that `use` newly names.
Any other organization of the writer may be named; one that is no target of the writer is left out, and one under an older epoch is stored and due.
A login, a transfer, an upload of another account and a `PUT /v1/subscriptions/{id}` or `PUT /v1/device/subscriptions/{id}` with `address` name the account anew, so the stored addresses of organizations they leave out end.
A missing one is `400 request_invalid` with the pointer `/address` or `/addresses` and `detail.reason` `address_required`; nothing is stored.
Both are refused for every other kind of credential (`params_invalid`).
A write without a request (a renewal, a re-seal, a new version of a pool secret) may name `address` and `addresses`; without them the stored ones stay.
A `PUT /v1/me/credentials/openai_subscription` with `same_login` ([PR-3381](PR-3381.md)) changes only the owner's words: it needs no address and keeps the stored ones.

No client writes a record before its login completed: `claude.login` takes the subscription's own `mailbox` in its first request (mode `automatic` with `subscription_id`), and the device stores it with the login.

## Reads

- `own_subscription_address` gains `address` (`owner_subscription_address`, null only for a record from before that has none) and `owner_due` (true for that record, and while the address is sealed under an older epoch than the record).
- Each entry of `GET /v1/me/subscriptions/usage` for a subscription of another owner carries `address`.
- The overview of an organization's subscription value lists no subscription whose address the organization does not hold; its cost stays in the sums.
- `GET /v1/device/subscription-addresses` carries both; `PUT /v1/device/subscriptions/{id}/addresses` and `PUT /v1/subscriptions/{id}/addresses` take the optional `address`, and `addresses` may be empty with it.
- `quota.need.cause` gains `address_unknown` (a record from before whose account nobody names, whether its login works or has ended; its owner is told to log it in again) and `login_incomplete` (a record that holds no login and nothing a login left; the hub removes it once it is 30 minutes old by the hub's time).
  `login_incomplete` carries `version`, the version of the record the device opened; the hub removes nothing while another version is stored, and nothing without the record's `subscription_id` beside it.
  No answer names either: such a record is in no list.
- A row of the one list (`list=one`, [PR-3381](PR-3381.md)) carries the optional `failure` of the newest measurement, as every listed row does.
- `shared_subscription_row` gains `need`, as the owner reads it in `subscriptions[].need`; absent from an older hub.
- The cause `unreadable` of `subscription_need` is now stored by the hub for every reading the provider refused without a need of the device, with the time of the first refusal; such a record is not usable in any answer (ADR-1892 section 6f).

## Compatibility

- The hub announces the change with `subscriptions.addresses: true` in the device state.
- A device announces the feature `subscriptions.addresses`; the hub offers a login (`subscription_login`, `subscription_parallel`, `subscription_screen`, `program_login`) only to a device that did, so no login ends in a refused write.
- The hub keeps up to 64 announced tokens (`agent_hub.device.features.MAX_FEATURES`, before 60), because the largest announcement holds 63 together with `log.capacity` ([VM-SLOTS](VM-SLOTS.md)) and `model.own_records` ([ADR-1882](../../docs/platform/adr/1882-review-2-prefers-the-accepted-second-program-model.md)); `devices[].features` of `GET /v1/me/devices` and `extra` of `device_feature_difference` take as many.
- Until a device runs the new runner it is offered no login, and a login ordered on it is `409 peer_outdated`.
- A page of before that is still open does not know the new form of `address` and is loaded again.
- The previous hub code runs on the new schema, except that it cannot create a subscription record.
- A new runner sends `address` and `addresses` only to a hub that announces the change, so a login ordered through an older hub is stored as before.
- `claude.login` in mode `manual` without `subscription_id` carries the account's `email`, which that login names nowhere; the device refuses one without it, as from a page of before.
- An older web client or agent tool that creates a subscription gets the refusal above; its user updates it.
