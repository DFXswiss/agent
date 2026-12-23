# SUBSCRIPTION-ADDRESS – The address of a subscription, sealed in its record for the organization's members

Contract change (ADR-027 section 3) of the second amendment of 2026-12-23 to
[ADR-1892](../../docs/platform/adr/1892-subscriptions-owned-by-an-organization.md), section 6c (owner order of
2026-12-23: every subscription is titled with its e-mail address; the placeholder "Name not known yet" is not
allowed).
It replaces the event kind `subscription.address` of the first amendment (section 6b), which never reached a release.

## Objects (`api/objects.json`)

- New `sealed_subscription_address`: `{org_id, epoch, sealed}`, `sealed` the base64url text of exactly 496 characters
  of nonce, ciphertext of the zero-padded `{email}` and tag (`docs/platform/spec/04-crypto.md` section 4.4d).
- New `subscription_address`: `{sealed, missing}`, exactly one of them set; `missing` one of `admins`, `owner`,
  `admins_login`, `owner_login`, `outside` - why the hub holds no address for the reader's organization.
- New `own_subscription_address`: `{id, kind, sealed, due}` - the addresses stored for one of the reader's own records
  (`sealed`, one per organization) and the organizations where one is due (`due`).
- `address` (a `subscription_address`) is added to the shared rows of `GET /v1/me/subscriptions` and to the served
  entries of a session (not to `current`).
  The rows of `GET /v1/orgs/{org}/subscriptions` carry none: its admins read the addresses of the separate array
  `addresses` (with `records=sealed`, below).

## Endpoints

- `GET /v1/me/subscriptions` answers `own_addresses` (`own_subscription_address`, the owner's client writes what is
  due).
- `GET /v1/orgs/{org}/subscriptions` takes the optional query `records=sealed` (any other value `400 request_invalid`
  with the pointer `/records`), admins only, and then answers `records` (every `claude_subscription` record of the
  organization sealed as stored, `{id, record}`, at most 200, one statement `orgowned.SEALED`) and `addresses`
  (`own_subscription_address` per record), so an admin's client opens and seals in one request.
- New `PUT /v1/subscriptions/{id}/addresses` (`api/subscription-addresses.request.json`, `.response.json`):
  `{addresses: [sealed_subscription_address]}`, at most 50, answers `{written}`.
  Only an active admin of the owning organization (organization-owned record) or the owner (a person's record) writes.
  Anyone else, and a request for an unknown record or a record of another kind, gets `404 not_found`, as a read of the record would.
  Each `org_id` must be a target organization the writer may write - the owning organization for an organization's record, any organization of the owner for a person's record -, named once, with `epoch` its current member scope epoch.
  An item that breaks this is `400 request_invalid` with the pointer `/addresses/<n>/org_id|epoch|sealed` (no new error code).
  The table `hub.subscription_address` is append-only (migration `20261223200000_subscription_address`); the newest
  row per record and organization counts.
- A login with a new account of a record whose new address the platform device cannot seal (Limit 1) stores a
  cleared row in the same transaction; renewals and re-seals keep the address.
  Both device writes of a login clear it, each when it answers a device request: `PUT /v1/device/subscriptions/{id}` and `PUT /v1/device/credentials/{owner}/{kind}` of a subscription kind.
- Fixtures `api/subscription-addresses.request/{valid/one,valid/two-orgs,valid/absent,invalid/short-sealed,
  invalid/zero-epoch,invalid/plain-address,invalid/empty,invalid/no-version,invalid/zero-version}.json`,
  `api/subscription-addresses.response/{valid/basic,valid/repeat,invalid/missing-unchanged,invalid/too-many,
  invalid/extra-field}.json`.

## Follow-up of the second review (pull requests 2355 and 2372)

- `own_subscription_address` carries `version` (required, 1 to 2147483647): the record version the hub stored when it
  answered.
- `PUT /v1/subscriptions/{id}/addresses` takes `{version, addresses}` (`version` required) and answers
  `{written, unchanged}`; the items are `written_subscription_address` (`objects.json`), whose `sealed` may be null.
- A `version` other than the stored record's is `409 version_conflict` with `detail.expected` (an existing code); the
  client loads again.
- `sealed` null ends the stored address of that organization: the writer's verified record names no address; the hub
  stores a row with the reason `absent`.
- An item named exactly as stored is not appended again and counts under `unchanged`.
- A login or an owner's upload of the primary record clears only when it stored a new version; the owner's upload
  (`PUT /v1/me/credentials/{kind}`) clears when it replaces the account or names none.
- Hub migration `20261223202432_subscription_address_head` adds `record_version`, the reason `absent` and the
  projection `hub.subscription_address_head`; migration `20261223200000_subscription_address` is unchanged.
- An older client that sends no `version` is refused `400 request_invalid` at `/version`; it never stores an address.
- `subscription_address.missing` adds `absent`: the record's login names no address, so the newest stored row ended it.
- `subscription_address` states its exclusivity in the schema (`oneOf`): `sealed` set and `missing` null, or `sealed`
  null and `missing` set (fixtures `api/subscriptions-list.response/{valid/address-absent,invalid/address-neither,
  invalid/address-both}.json`).
- `missing` is decided over the organizations the owner may write for (the owning organization, or each of the owner's
  organizations for a person's record): a row of an organization the owner left counts no more and the reason is
  `outside`, also when another operator is still a member.

## Events

- The kind `subscription.address` is removed: `POST /v1/events` and `GET /v1/scopes/{scope}/events` answer
  `400 kind_not_allowed` naming it (fixture `api/events-post.request/invalid/removed-kind-subscription-address.json`).
  Events stored under it stay in `hub.event` (E-66); readers skip them as an unknown kind (E3).

## Compatibility

- An older hub has no addresses: the web and the agent tool then say that the address is not loaded, with the step
  that repairs it (update and run `agent-platform subscriptions addresses`).
- An older web client and agent tool ignore the new fields and never call the new endpoint.
- Existing records get their addresses once through `agent-platform subscriptions addresses` (owner) and
  `agent-platform subscriptions addresses --org <org>` (admin), or the next sign-in of the web.
- No guest, runner or MCP contract change.
