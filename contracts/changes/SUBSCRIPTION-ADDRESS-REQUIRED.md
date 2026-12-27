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
A missing one is `400 request_invalid` with the pointer `/address` or `/addresses` and `detail.reason` `address_required`; nothing is stored.
Both are refused for every other kind of credential (`params_invalid`).
A write without a request (a renewal, a re-seal) may name `address` and `addresses`; without them the stored ones stay.

## Reads

- `own_subscription_address` gains `address` (`owner_subscription_address`, null only for a record from before that has none) and `owner_due` (true for that record).
- `GET /v1/device/subscription-addresses` carries both; `PUT /v1/device/subscriptions/{id}/addresses` and `PUT /v1/subscriptions/{id}/addresses` take the optional `address`, and `addresses` may be empty with it.
- `need.cause` gains `address_unknown`: a record from before whose account the provider names no address for; its owner logs it in again.

## Compatibility

- The hub announces the change with `subscriptions.addresses: true` in the device state.
- A device announces the feature `subscriptions.addresses`; the hub offers a login (`subscription_login`, `subscription_parallel`, `subscription_screen`, `program_login`) only to a device that did, so no login ends in a refused write.
- An older web client or agent tool that creates a subscription gets the refusal above; its user updates it.
