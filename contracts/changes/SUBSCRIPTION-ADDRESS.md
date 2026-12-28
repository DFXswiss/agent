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
- Fixtures `api/subscription-addresses.request/{valid/one,valid/two-orgs,invalid/short-sealed,invalid/zero-epoch,
  invalid/plain-address,invalid/empty}.json`, `api/subscription-addresses.response/{valid/basic,invalid/zero,
  invalid/extra-field}.json`.

## Follow-up of the second review (pull request 2355)

- `own_subscription_address` carries `version` (required, 1 to 2147483647): the record version the hub stored when it
  answered.
- `PUT /v1/subscriptions/{id}/addresses` takes `{version, addresses}` (`version` required); the items are
  `written_subscription_address` (`objects.json`), whose `sealed` may be null; the answer stays `{written}`.
- A `version` other than the stored record's is `409 version_conflict` with `detail.expected` (an existing code); the
  client loads again.
- `sealed` null ends the stored address of that organization: the writer's verified record names no address; the hub
  stores a cleared row, the form a login stores (no new reason, no migration).
- The owner's upload of the primary record (`PUT /v1/me/credentials/{kind}`) clears the stored addresses when it names
  another account than the stored version, or none.
- The owner's upload of a new version of the primary `openai_subscription` record, which names no account, clears the
  stored addresses every time; a repeat of the stored bytes keeps them (Review 1 of pull request 2355).
- The client's `version` is the one in the signed header of the record it opened, never `version` of
  `own_subscription_address`, which the hub reads in another statement than the records (Review 1 of pull request
  2355); the contract is unchanged.
- An older client that sends no `version` is refused `400 request_invalid`; it never stores an address.
- Fixtures `api/subscription-addresses.request/{valid/no-address,invalid/no-version,invalid/zero-version}.json`; the
  other fixtures of the request carry `version`.

## Follow-up of Review 2 of pull request 2355

- `PUT /v1/subscriptions/{id}/addresses` takes `{version, sig, addresses}` (`sig` required, `common.json#/$defs/b64u_64`): the signature of the record the writer opened.
- The hub compares `version` and `sig` with the stored record under its row lock; another one is `409 version_conflict` with `detail.expected` (an existing code).
- So a delayed write or clear never reaches a record deleted and created again under the same ID and version (no migration).
- `DELETE /v1/subscriptions/{id}` and `DELETE /v1/me/credentials/{kind}` of a subscription kind end the stored addresses of the record (a cleared row).
- `version` of `own_subscription_address` is the version the hub observed, for information only; a writer names the version in the signed header of the record it opened.
- An older client that sends no `sig` is refused `400 request_invalid`; it never stores an address.
- Fixture `api/subscription-addresses.request/invalid/no-sig.json`; the other fixtures of the request carry `sig`.
- `credentials/claude_subscription.json`: `use.orgs` gains `uniqueItems: true`, the rule its description named already (each organization at most once, checked by the clients and the runner); fixture `credentials/claude_subscription/invalid/use-orgs-uniqueItems.json`.
- One invalid fixture per constraint of the credential contracts of both subscription kinds, named by the constraint, below `fixtures/credentials/`.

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

## Follow-up of pull request 2372

- `PUT /v1/subscriptions/{id}/addresses` answers `{written, unchanged}`: an item that equals the current row of its organization (the same record version, sealed under the same epoch, or ended for the same version) is not appended again and counts under `unchanged`.
- Only the same sealed text is unchanged: a new sealing of the same version and epoch is written, so a writer repairs a stored text that does not open or names another address.
- A writer with more than 50 due organizations writes them in batches of at most 50 (`MAX_WRITE`); the clients report an outcome per record.
- `sealed` null stores a row with the new reason `absent` and the record version it ends, so an ended address is no more due on every visit.
- `subscription_address.missing` adds `absent`: the record's verified version names no address.
- `subscription_address` states its exclusivity in the schema (`oneOf`): `sealed` set and `missing` null, or `sealed` null and `missing` set.
- Fixtures `api/subscriptions-list.response/{valid/address-absent,invalid/address-neither,invalid/address-both}.json`.
- Fixtures `api/subscription-addresses.response/{valid/repeat,invalid/missing-unchanged,invalid/too-many}.json`; `invalid/zero` is gone, because a write of only unchanged items answers `written` 0.
- `missing` is decided over the organizations the owner may write for (the owning organization, or each of the owner's organizations for a person's record).
- So a row of an organization the owner left shows no stored address and names `outside`, also when another operator is still a member.
- A login with `request_id` clears only when it stored a new version; an idempotent repeat of the stored bytes clears nothing.
- A clear (a login, the deletion of a record, the creation of one under a retired ID) also ends a row `absent`, so a record created again under the same ID and version is due again; a row a login already cleared is not cleared again.
- Hub migration `20261224090137_subscription_address_head` adds `record_version`, the reason `absent` and the projection `hub.subscription_address_head`, which every read of the current addresses and the clear of a login probe by its primary key.
- Migration `20261223200000_subscription_address` is unchanged.

## Follow-up of pull request 3617

- `missing` of a served subscription of a session goes by the present holder of the record, not by `owner_id`, the owner at the use.
- `outside` therefore also names one that another organization or a person outside holds now; the answer never names that holder.
- Only the description of `subscription_address` changes: no field, no new reason, no fixture.
- [SUBSCRIPTION-ADDRESS-REQUIRED](SUBSCRIPTION-ADDRESS-REQUIRED.md) takes `missing` away: a subscription whose address is not stored is no entry of the session, whoever holds it now.
