# ADR-1892: A subscription can be owned by an organization, and every admin has the owner's full access

Status: Proposed (2026-12-21); amends [ADR-078](078-github-identities.md) and rule KM-35 of the [key model](../key-model.md) for the `cred` scope of an organization, and [ADR-090](090-every-subscription-logged-in-centrally.md) section 1 (the owner of a subscription).

- [KONZEPT](../KONZEPT.md): [E-31](../KONZEPT.md#e-31), [E-50](../KONZEPT.md#e-50), [E-62](../KONZEPT.md#e-62), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: A subscription record may be owned by an organization instead of a user.
  It is sealed under the organization's credential key, and every active admin of the organization (with the admin's agents) is a reader of that key, so every admin has exactly the access the single user owner has today, the subscription's own mailbox included.
  Existing subscriptions move to the organization without a new login: their owner's client seals each record again under the organization's key, item by item, as a transfer job whose status the Agent API shows.
  Behind the switch `org_subscriptions` (`src/agent_hub/features.json`).

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-21

The owner decided on 2026-12-21:

- All subscriptions whose address ends in `@dfx.ag` belong to the organization DFX.
- "Every other admin of the organization DFX must have full access exactly like the current owner, including the mailbox."
- "There must be no difference."
- This holds for admins added later; an admin who is removed or demoted loses the access.

## Context: how a subscription is sealed today

- A subscription is a row of `hub.credential` of kind `claude_subscription` (`agent_hub.credentials.records`, ADR-090).
- Its body (`contracts/credentials/claude_subscription.json`) holds the login - the access token, the refresh token, its expiry, the plan - and, in the field `mailbox`, the subscription's own mailbox: IMAP host, port, user, password and address (KOR-73, ADR-100).
- The record is sealed under the owner's credential key `CK_e`: `ct = AES-GCM(k_cred, body)` with `k_cred = HKDF(CK_e, salt, "credential")`, signed by its author ([04-crypto.md](../spec/04-crypto.md) section 4.4, `agent_hub.crypto.credential`).
- `CK` is held by the owner's clients (browser, agents, KM-40), by the devices assigned to a workgroup in which the owner has explicit access (KM-13), and by every platform device through `hub.platform_cred_wrap`, the owner's `CK` sealed to the platform key (ADR-470, `agent_hub.platformkey.store`).
- The platform device or central executor that measures the owner opens the record, renews the login and writes the new version back under the current epoch (`agent_hub.subscriptions.routes`, `agent_hub.credentials.renewal`).
- The hub holds no key and sees only owner, kind, version and epoch (KM-36).
- So only the owner can open, re-login, change or remove a subscription, and only the owner's dashboard shows its cases "waiting for login or check".

An organization already owns records: the company GitHub records of ADR-078, sealed under the organization's own `cred` scope.
Their only readers are the organization's devices; an admin wraps each epoch but never reads it (KM-35).

## Decision

### 1. Data model

- The owner of a `claude_subscription` record is a user (`owner_kind = user`, as today) or an organization (`owner_kind = org`, `owner_id` the organization).
- The check `credential_org_check` of `hub.credential` admits `claude_subscription` next to `github` for an organization's record.
- An organization's subscription is never primary and has the same body, the same API objects and the same mirrors (`hub.subscription_use`, `hub.subscription_quota`, the usage and history rows keyed by the record ID) as a user's further subscription.
- The record keeps its ID when it moves to the organization, so every reading, limit, usage row and history entry of it stays attached.
- `hub.subscription_transfer` keeps a transfer job: the organization, the starting admin, the direction (`to_org` or `to_user`), its filter as text, its state and times.
- `hub.subscription_transfer_item` keeps one row per record of a job with its state (`pending`, `done`, `failed`), the former and the new owner and the reason of a failure.
- The hub deletes neither (E-66).

### 2. Keys and sealing

- An organization's subscription is sealed under the organization's credential key `OCK_e` (the `cred` scope with the organization's ID), in the record form of 04-crypto.md section 4.4 unchanged.
- **Readers of `OCK`** (rule W2, `cred_readers` in the hub, the runner copy and the web core): every active device assigned to a workgroup of the organization (as before), every active admin of the organization, and every agent of such an admin that is not revoked (KM-40).
- A non-admin member is no reader; a removed or demoted admin is no reader from the entry on.
- Writes of an organization's subscription are sealed under the current epoch, as a user's further subscription; unlike a company GitHub record they create no new epoch.
  Authors: an active admin, an admin's agent that is not revoked, or a device that holds the key.
- **Platform devices**: an admin's client (or a platform device that holds `OCK`) seals `OCK` for the platform key in `hub.platform_cred_wrap` (`user_id` holds the organization's ID; the column has no foreign key), as ADR-470 does for a user's `CK`, so the central executor opens, renews and measures the organization's subscriptions like a user's.
  `readable_for_platform` answers for an organization: an active platform device that is a member of the organization.
- **Admin added**: catch-up (04-crypto.md section 5.11) wraps every epoch of `OCK` for the new admin, from any holder; no step of a person.
- **Admin removed or demoted, member left**: the organization's `cred` scope is never in R of the membership batch (like a user's `CK`, KM-20).
  The hub marks it due: `GET /v1/orgs/{org}/subscriptions` answers `rotation_due` while a holder of the current epoch is no reader any more.
  An admin then runs `agent-platform subscriptions org-rotate --org <org>`: the tool draws `OCK_{e+1}`, wraps it for every remaining reader and seals every record of the organization again under it in one request (`POST /v1/orgs/{org}/credentials/rotate`, all or nothing); the platform devices of the organization seal the new epoch for the platform key by themselves.
  The rotation is a step of an admin, not automatic: no client runs it by itself yet, which is the gap this decision leaves; until then the hub refuses every route of a removed admin at once (section 3), and what the former admin read before stays with it, as for every rotation.

### 3. Rights

- Every active admin of the organization has the owner's rights on each of its subscriptions: read the record and its limits, re-login (`claude.login`, automatic or with the link), answer a check for humans, log out, rename, note, change the use, change the own mailbox, remove.
- There is no difference between admins: the check is `rights.ORG_ADMIN` on the owning organization at the time of the request, read from the projection of the verified membership log.
- A non-admin member, a former admin and anybody else get `404 not_found` for the record (its existence does not leak), as for another user's record today.
- A device request (`claude.login`) for an organization's subscription is signed by the admin and accepted by a device only while its verified log names the signer an active admin of the owning organization.
- Sessions of the organization use the subscription by its sealed `use`, as before; the release rule of ADR-788 takes an organization as owner when the use names that organization.
- **Dashboard**: the figure "Action needed" and the case "subscriptions waiting for login or check" (`owner_requests`, the attention list) show an organization's subscription to every active admin of it.

### 4. Transfer

- `POST /v1/orgs/{org}/subscription-transfers` (admin of `org`, switch on) records a job with the IDs of the caller's own further subscriptions it moves and the filter text, for example `domain=dfx.ag`; it moves nothing itself.
- The caller's client (`agent-platform subscriptions transfer --org <org> --domain dfx.ag`) opens each of its own further subscriptions, keeps those whose address ends in the domain, and for each one seals the same body again under the organization's current `OCK` epoch with the same record ID and the next version.
- `PUT /v1/orgs/{org}/subscription-transfers/{job}/items/{id}` stores one such record in one transaction: the row of `hub.credential` changes owner and kind of owner, the mirrors that name the owner change with it, the item becomes `done`, and the change notices reach the organization's holders.
- No new login is needed: the tokens and the mailbox are the same bytes under another key.
- The bulk work runs in the client, one short request per subscription, never in one request; `GET /v1/orgs/{org}/subscription-transfers/{job}` shows the job and every item to every admin.
- **Rollback**: the former owner, while an admin, runs the same command with `--back`; it moves the job's records back under the former owner's `CK` (direction `to_user`), again item by item.

### 5. Audit

- `subscription.transfer_start` with the job, the organization, the direction and the count.
- `subscription.transfer_item` per item with the record, the former and the new owner and the result.
- `credential.put` and `credential.delete` with `owner_kind` `org` and the acting admin, as for a company record.
- `credential.rotate` with `owner_kind` `org` for a rotation of `OCK`.

### 6. Quota and measurement

- Readings, limits, usage and history stay keyed by the record ID, which the transfer keeps, so summaries, pools and the usage of the past stay correct.
- The use mirror keeps its organizations; the release rule names the organization as owner, so sessions of DFX keep using the moved subscriptions.

### 7. Performance

- Every new route reads or writes one job, one item or one record by key with an index, within 100 ms (ADR-1191); the list of a job is bounded by the at most 200 records an owner holds (`MAX_SUBSCRIPTIONS`).
- The bulk work is client-side, one request per item, with its status through the Agent API.
- The web client reads only the Agent API.

## Consequences

- KM-35 changes: an organization's `cred` scope has the active admins and their agents as readers, not only devices.
  Every admin can read every company record of the organization as well, the company GitHub records included.
- The admins' clients, and every device they use, hold the tokens and mailboxes of every subscription of the organization in clear while they use them.
- A removed admin keeps what it read before the rotation, as every removed reader of every scope.

## Owner decision of 2026-12-21 on the company records

- The owner decided on 2026-12-21 for option A: every admin of DFX may also read the company GitHub records sealed under DFX's credential key.
- So the organization's `cred` scope stays one key for its company records and its subscriptions; no scope of its own for subscriptions.

## Open questions for the owner

- Whether the KAS login of the mail provider (`credentials set-kas`, a record of a user) should move to the organization too.
  Recommendation: not now; an admin can set a subscription's own mailbox directly, and the KAS login stays with its user.
