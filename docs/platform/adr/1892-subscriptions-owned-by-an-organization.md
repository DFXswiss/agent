# ADR-1892: A subscription can be owned by an organization, and every admin has the owner's full access

Status: Proposed (2026-12-21); amended 2026-12-23 (section 6b: every subscription is titled with its address, sealed for the organization's members).
Amended again 2026-12-23 (section 6c): the address travels sealed in the record's addresses instead of an event, which replaces the event, the writers, the checks and the reads of section 6b.
Amended 2026-12-27 (section 6d): the measuring device stores the address, and a subscription is listed only with the outcome of its measurement; it ends Limit 1 and Limit 2 of section 6c.
Amended again 2026-12-27 (section 6e): a subscription cannot be stored without its address; it replaces what sections 6c and 6d say of a missing one.
Amended a third time 2026-12-27 (section 6f): a refused reading is a need with its time, for every reader, and never usable.
Amended 2026-12-29 (section 6g): readings, refusals and observed limits are kept with their record for every subscription, also a person's primary one.
Amended 2026-12-29 (section 6h): a limit the hub keeps centrally names its record as well.
Amended 2026-12-24 by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (section 1: the store admits several subscriptions of the second program per organization).
Amended 2026-12-27 by ADR-1882 (section "Built: one list and one shape"): an organization's list holds the subscriptions of both providers in one array and one shape, and the KAS login in a field of its own; where this record says `program_records`, that is the form for older clients.
Sections 6b and 6c amend [ADR-754](754-the-owner-of-an-organizations-shared-subscription.md) for the name of a row.
The decision amends [ADR-078](078-github-identities.md) and rule KM-35 of the [key model](../key-model.md) for the `cred` scope of an organization, and [ADR-090](090-every-subscription-logged-in-centrally.md) section 1 (the owner of a subscription).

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
  *Amended 2026-12-21 by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (section "Amendment of 2026-12-21: the organization's subscription"): the migration `20261221215857_org_program_subscription` widens it further to at most one primary `openai_subscription` record of the organization; the rule "never primary" below holds for its `claude_subscription` records.*
  *Amended 2026-12-24 by ADR-1882 (section "Amendment of 2026-12-24: several subscriptions of the second program per organization"): the migration `20261224093007_org_program_subscriptions` admits further `openai_subscription` records of the organization, never primary like its `claude_subscription` records; the routes by ID create one only while the switch `org_program_subscriptions` is on.
  By the owner decision of 2026-12-24 each agent program has a limit of its own, 200 further records per organization; neither takes places of the other's.*
  *Amended 2026-12-27 by ADR-1882 (section "Amendment of 2026-12-27: both programs alike for a person"): the limit counts the primary record too, and a new record of the organization serves it, for the first program by the use its client or login seals and for the second one by the mirror the database writes.*
  *Amended 2026-12-23 (owner decision on the KAS login, below): the migration `20261224120548_org_kas` admits one primary `kas` record of the organization as well.*
- An organization's subscription is never primary and has the same body, the same API objects and the same mirrors (`hub.subscription_use`, `hub.subscription_quota`, the usage and history rows keyed by the record ID) as a user's further subscription.
- The record keeps its ID when it moves to the organization, so every reading, limit, usage row and history entry of it stays attached.
- `hub.subscription_transfer` keeps a transfer job: the organization, the starting admin, the direction (`to_org` or `to_user`), its filter as text, its state and times.
- `hub.subscription_transfer_item` keeps one row per record of a job with its state (`pending`, `done`, `failed`), the former and the new owner and the reason of a failure.
- The hub deletes neither (E-66).

### 2. Keys and sealing

- An organization's subscription is sealed under the organization's credential key `OCK_e` (the `cred` scope with the organization's ID), in the record form of 04-crypto.md section 4.4 unchanged.
- **Readers of `OCK`** (rule W2, `cred_readers` in the hub, the runner copy and the web core): every active device assigned to a workgroup of the organization (as before), every active admin of the organization, and every agent of such an admin that is not revoked (KM-40).
  (Superseded on 2026-12-21 for the devices: only the central executors among them, section 6 "Amended 2026-12-21".)
- A non-admin member is no reader; a removed or demoted admin is no reader from the entry on.
- Writes of an organization's subscription are sealed under the current epoch, as a user's further subscription; unlike a company GitHub record they create no new epoch.
  Authors: an active admin, an admin's agent that is not revoked, or a device that holds the key.
- **The hub's verdict follows the same readers** (`agent_hub.subscriptions.verdict`, ADR-082 §9.14, read by "My subscriptions", the attention count, the subscription health check and the access decision of ADR-818):
  a stored record of the organization is `verified` exactly when its author is a reader of `OCK` by the organization's own verified log (`cred_readers` of that log, the rule of `org_cred_readers` with its admins),
  its signature verifies under the key that log names for the author, and its epoch is an epoch of `OCK` the hub holds; else it is `unverifiable`.
  A member that is no admin, a removed or demoted admin, a revoked agent, a device outside the organization's workgroups or decertified, and an admin of another organization write nothing that verifies.
  Like the stored wraps of the admins, the verdict does not read the switch `org_subscriptions`.
  *Amended 2026-12-23 ([ADR-418](418-subscription-mailboxes-from-kas.md), "The author of the organization's record: a former reader"):* the hub keeps no stored verdict for the organization's `kas` record (a verdict places sessions on subscriptions, and no session uses it); it shares the readers of `OCK`, the right and the `404` rule of this section, and the clients verify its author.
  The clients open it also when its author was an admin of the organization (or an admin's agent that is not revoked, never a device) in an earlier state of the verified log and left, but only under the newest epoch of `OCK` the client holds.
  So the remaining admins read it and the all-or-nothing rotation is not blocked by the record's author, and nothing a former admin signs under an older epoch after the rotation opens.
  This holds only while the remaining admins hold the current epoch, which they lose when the admin who made that epoch leaves (see "Open questions").
  Before the rotation, and for a client that has not received the newest epoch yet, the former admin's signature under the epoch it still holds is accepted (`rotation_due` marks it).
  Every other record of the organization keeps the rule of the current readers.
  *Fixed 2026-12-22:* the verdict looked for the readers only in the organizations the owner is a member of; an organization is a member of none, so every record of an organization was `unverifiable` and no session was placed on it.
- **Platform devices**: `OCK` is never sealed for the platform key (amended after the review after the merge of #1913): a platform device holds it only as a device reader, that is while it is assigned to a workgroup of the organization (KM-35), like every other device.
  (Superseded on 2026-12-21: a device is a reader only while a valid central certificate names it, section 6 "Amended 2026-12-21"; a platform runner device never.)
  The organization's member platform devices outside its workgroups therefore read neither its subscriptions nor its company records; the readers stay those of the owner's decision of 2026-12-21 (the devices of KM-35 and the admins).
  A central executor measures and renews the organization's subscriptions only while it is assigned to one of its workgroups; otherwise the organization's own devices that hold `OCK` do (superseded on 2026-12-21: only a central executor, section 6 "Amended 2026-12-21").
  Records written before this amendment by a member platform device outside the organization's workgroups (a renewal it made while it held `OCK` through the platform key) carry an author no reader accepts any more: every runner refuses such a version (`wrap_unauthorized`), so it is neither measured nor renewed.
  A login over it and `org-rotate` open the stored version and refuse it too (`author_not_writer`; `org-rotate` is all or nothing, so one such version blocks the rotation of the whole organization).
  The remedy opens nothing: an admin removes that subscription (`agent-platform subscriptions remove --id <id>`, `DELETE /v1/subscriptions/{id}`, which checks the right and not the record).
  The admin then adds it anew as an own subscription (`agent-platform subscriptions add`, its own mailbox set again) and moves it to the organization by a transfer (`agent-platform subscriptions transfer --org <org> --domain <domain>`, which opens only the admin's own record); then `org-rotate` runs again.
- **The key rule holds with the release, the switch gates the features**: the hub stores a wrap of `OCK` for an admin or an admin's agent whatever the switch `org_subscriptions`, and answers only a wrap that exists already as `ignored`.
  A runner takes `ignored` for done, so a wrap the hub dropped while the switch was off would never be sent again once it is on; the owner's decision (all admins have the owner's access, option A on the company records) needs no switch for the key.
  The switch gates every route, request and new record of an organization's subscriptions; the elected device's renewal of a stored one is written whatever the switch, because the provider rotates the refresh token with the renewal and a refused write would leave a dead login.
- **Admin added**: catch-up (04-crypto.md section 5.11) wraps every epoch of `OCK` for the new admin, from any holder; no step of a person.
  *Fixed 2026-12-26:* only a device that held `OCK` did so; the hub's `GET /v1/orgs/{org}/catch-up` did not list these slots, and the agent tool and the web client dropped them.
  So in an organization without such a device the new admin got `org_key_missing` until another admin ran `org-rotate`.
  The hub now lists them for every admin and admin's agent that holds the epoch through a wrap of a current reader, and both clients deliver them: the tool with the command that promotes the member and after every later writing command, the web client after every log change and every 10 minutes.
  Neither the hub's list nor the clients name a device for this key: among the devices only a central executor may read it (section 6 "Amended 2026-12-21").
  Both send at most 20 wraps per request, so the hub answers each within 100 ms (ADR-1191).
- **Admin removed or demoted, member left**: the organization's `cred` scope is never in R of the membership batch (like a user's `CK`, KM-20).
  The hub marks it due: `GET /v1/orgs/{org}/subscriptions` answers `rotation_due` while a holder of the current epoch is no reader any more.
  An admin then runs `agent-platform subscriptions org-rotate --org <org>`: the tool draws `OCK_{e+1}`, wraps it for every remaining reader and seals every record of the organization again under it in one request (`POST /v1/orgs/{org}/credentials/rotate`, all or nothing).
  *Amended 2026-12-27:* with more than 100 records or 900 KiB of ciphertext the tool uploads them in parts first and the last request switches the key and every record at once, still all or nothing ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md), "Built: a limit per program" point 5).
  The rotation is a step of an admin, not automatic: no client runs it by itself yet, which is the gap this decision leaves; until then the hub refuses every route of a removed admin at once (section 3), and what the former admin read before stays with it, as for every rotation.

### 3. Rights

- Every active admin of the organization has the owner's rights on each of its subscriptions: read the record and its limits, re-login (`claude.login`, automatic or with the link), answer a check for humans, log out, rename, note, change the use, change the own mailbox, remove.
- There is no difference between admins: the check is `rights.ORG_ADMIN` on the owning organization at the time of the request, read from the projection of the verified membership log.
- A non-admin member, a former admin and anybody else get `404 not_found` for the record (its existence does not leak), as for another user's record today.
- A device request (`claude.login`) for an organization's subscription is signed by the admin and accepted by a device only while its verified log names the signer an active admin of the owning organization.
  The hub admits, lists, delivers and keeps such a request by one rule (`_serves` of `agent_hub.requests.store`): the device holds the organization's key while the sender is an active admin - never the sender's own `CK`, so an admin without own access to the device's workgroup is served like any other.
  The device choice follows the same rule (amendment of 2026-12-22): `GET /v1/me/devices` with a subscription purpose and `org` names for an active admin of `org` the devices that hold its key now (`eligibility.HOLDERS`), with `can`, presence and the runner-version rule as for every row.
  So an admin the organization admitted without its consent (ADR-060, no own `CK` there) or without own workgroup access finds the device the hub prefers; the tool keeps its own check of the device against the verified log (`devicereq.org_device_keys`).
  The admin's own `CK` eligibility and every other purpose stay as they were.
- The routes of this ADR declare the right `org:admin` and check it with `rights.ORG_ADMIN` (`rights.can`, `rights.require`), the existing check, `404 not_found` otherwise.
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
- The use mirror keeps its organizations; the release rule names the organization as owner, so sessions of DFX keep using the moved subscriptions (on which device: amended 2026-12-21 below).
- The election of the measuring device (`agent_hub.usage.polling`) takes an organization as an owner: its devices are those that hold `OCK` now (`eligibility.ORG_KEY_HOLDER`: its active devices assigned to one of its workgroups with a wrap of the current epoch), the central executors among them first as for a user; the release of a subscription to a device (`eligible_owners`) reads the same rule.
  Amended 2026-12-21 by the owner's order "ich will jetzt die richtige lösung wo die abos auf dem hub gemanaged werden, nichts anderes": once a central executor is eligible for an owner, only central executors are candidates, for a user and for an organization alike.
  A device of an organization is no candidate any more then; before, the online device of an organization with the smaller ID took the duty and the executor's readings were refused as `forbidden`.
  Deviation: the election reads the hub's tables, `holds` and `writes_for` the verified log (`org_cred_readers`, without the devices `PlatformState.excluded` names).
  A device the log no longer names a reader - a platform device certified again with new keys, or one of an organization that lost its platform access - keeps its wrap of the current epoch and so stays a candidate.
  Elected, its readings and renewals are refused, and the organization's subscriptions wait until the organization's key rotates (`rotation_due` marks it due, `agent-platform subscriptions org-rotate`).
  Both cases are rare steps of the operator; filtering them in the election needs a fact of the log in the tables, left for a later change (test `test_a_device_the_log_excludes_but_that_holds_a_wrap_is_still_a_candidate`).
  The elected device measures the organization's subscriptions (`quota` items, `quota.need`) and renews them without a request (`renewal.may_renew`); a renewal handed to a central executor goes to one that holds `OCK` (`writes_for`).

**Amended 2026-12-21 (owner, pull request #1962): only the central executor.**
The owner's words (about 20:45 UTC, verbatim): "ich will jetzt die richtige lösung wo die abos auf dem hub gemanaged werden, nichts anderess"; runner devices are Lima VM hosts only (ADR-538, rule E-78).
This replaces the election above and the sentence of section 2 that the organization's own devices measure when no central executor is assigned:

- Only a central executor that takes the measurement and holds the current epoch of `OCK` is elected for an organization's subscriptions; no other device - platform runner device or device of an organization - is a candidate, also while no central executor runs.
  While none is elected, nobody measures or renews them; no device takes the duty back (ADR-092 section 2).
- Among devices, only the devices named by a valid central certificate are readers of `OCK` (rule W2 of an organization's `cred` scope); the admins and their agents stay readers.
  A device that held an earlier epoch keeps it until the next rotation (`rotation_due`, `agent-platform subscriptions org-rotate`), which wraps the new epoch for no runner device.
- The release of an organization's subscription to a session (`eligible_owners`, first bullets of this section) no longer needs the session's own device to hold `OCK`: it is released to a session whose model requests go through the relay of a central executor that holds `OCK`.
  Without that, no session of the organization gets one of its subscriptions once no runner device holds the key; the sentence above that the release reads the election's rule is replaced by this one.
- The organization's company GitHub records under `OCK` follow the same rule: their device readers are the central executors.
  The executor executes no operation type yet (ADR-538 section 4b point 8), so after the rotation every GitHub operation with a company identity of the organization fails until it does; the rotation runs only on the owner's decision to accept that (central-executor.md section 13.1, gate 4).
- This amends KM-35 of the key model for an organization's `cred` scope.
- Persons' subscriptions: once a central executor takes the measurement, no other device measures or renews them either (ADR-538, amendment of 2026-12-21); their `CK` sealed for the platform key leaves the runner devices only with ADR-538 P5 and P6, which are not built (central-executor.md section 13.11).
- The deviation above (a device the log no longer names a reader stays a candidate) is narrowed to central executors.
- The activation in production is central-executor.md section 13; its gate 3 names the code (election, key rule, release rule).

### 6a. Amended 2026-12-22: the whole path of an admin's login

After the device choice (section 3) an admitted admin still could not take a waiting subscription to measured; the path is fixed end to end, for every active admin alike, with or without own consent or workgroup access.

- The web lists it: `/subscriptions/orgs` ([ADR-796](796-calm-pages.md) section 13) shows an active admin exactly the subscriptions `owner_requests` of `GET /v1/orgs/{org}/subscriptions` names (the rule of the tile "Needs a decision", `summary.org_owner_keys`).
  Each has its name and address opened with the organization's key (`web/src/core/subscriptions/orgs.ts`).
- The web logs it in: "Log in now" sends `claude.login` naming the organization (`owner`, `org_id`) to a device the hub names for the organization's key and its verified log confirms, and every follow-up - the code, the click into the check for humans, the relay - names it as well (`web/src/core/requests/client.ts`).
- The device takes the admin's click: a login of an organization's subscription acts for the organization, so its requester is never its owner; the device now takes the click, the consents and the screen of an active admin's own identity (`Incoming.person`, runner version 9), never those of an agent;
  since 2026-12-27 the admin's agent gets the screen too ([ADR-106](106-vnc-when-a-human-is-needed.md) section 3b).
- The screen: an admin's `vnc.open` of such a login names the organization, the hub admits, keeps and tunnels it by the device rule of the organization's key (`store.ORG_SCREEN_KINDS`, `store.serves`), and the tool sends it so (`vnc --login`);
  since 2026-12-27 the button on agent.dfx.swiss sends it so too and opens the admin's own viewer ([ADR-106](106-vnc-when-a-human-is-needed.md) section 3a).
- The relay and every later step of the tool: `GET /v1/device-requests/{id}` names the request's organization (`org_id`), so `claude login --request --code`, `subscriptions check` and `vnc --login` reach the device of its key without `--org`.
  *Amended 2026-12-27 by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (section "Amendment of 2026-12-27: one login for both programs"): `subscriptions login --request` follows the login of either program and stands beside `claude login --request`.*
- Write-back, measurement and the counts worked already: the device writes the new login under the organization's key while answering the admin's request, the measuring central executor's next reading clears the need, and the list, the tile and `GET /v1/health/subscriptions` go down (`test_an_admitted_admin_takes_an_organizations_subscription_from_waiting_to_measured`).
- The own mailbox: the tool set it already (`subscriptions mailbox --id`), and the web now sets, removes and checks it under the organization's key as well.
- `rotation_due` refuses nothing by itself: a login, a write-back and a renewal need a central executor that holds the current epoch of the organization's key and reads it by the verified log, whatever former holders remain.
  Only while no such executor holds it does no device serve the organization's login; the web then names no device and the rotation (`agent-platform subscriptions org-rotate`), which the owner's gate of central-executor.md section 13 decides.

### 6b. Amended 2026-12-23: every subscription is titled with its address, sealed for the members

The owner's order of 2026-12-23: every one of these subscriptions shows its e-mail address; the placeholder "Name not known yet" is not allowed for a subscription.

Section 6c replaces the event `subscription.address` of this section and everything built around it (the writer check, the bound per record, the paged reads, the readers' second check); the defect, the display rule, the second program's address and the pool's limit stay as written here, with the reasons of section 6c.

- Defect: "My subscriptions" named a subscription of another owner by its owner's member name (ADR-754), and for a subscription of the organization - whose owner is no person - it showed "Subscription of Name not known yet".
  The address of such a subscription stands only in its sealed record, which only an admin opens (section 2); a member who may only use it saw nothing of it.
- Decision: the client that opens a record writes its address once more as the org-scope event `subscription.address` (`ref` the record ID, body `{email}`, `contracts/changes/SUBSCRIPTION-ADDRESS.md`), sealed with the organization's scope key like every sealed name of the organization (`member.name` of ADR-073, the names of ADR-906).
  Every member opens it in the browser; the hub stores ciphertext and never sees the address (KM-36 holds); a member of another organization holds no key of that scope and receives none of its events.
  No new cryptography, no new endpoint, no migration: `POST /v1/events` and the event reads take one more kind, and the hub checks its writer (below).
- Writers, an admin: once per sign-in, an active admin's browser reads the organization's subscriptions with every record sealed as stored in one request (`GET /v1/orgs/{org}/subscriptions?records=sealed`, new optional query value).
  It opens the records without an address with the organization's credential key, also the organization's record of the second program, and sends the addresses in one request (`web/src/core/subscriptions/orgs.ts` `syncOrgAddresses`).
  So the sync is a fixed number of requests whatever the number of records, never one request per record.
- Writers, an owner: the owner's browser writes the address of each own record into each organization where a row of it is visible to other members, whenever it is missing or changed (`web/src/core/subscriptions/addresses.ts` `addressWrites`, decision of 2026-12-23).
  The record of the own sessions (the primary record and the own login of the second program, use `own`) serves the owner's sessions in every organization, so its address goes into every organization the owner opens; a shared record into each organization its use names and, for a holder of the platform role `operator`, each one its pool reaches; a record only to look at into none.
- The second program's login (decision of 2026-12-23): its record (`openai_subscription`) holds the program's access token, a JWT whose claims name the account (`https://api.openai.com/profile`.`email`, else `email`).
  The client that opened the record takes the address from these claims (`tokenAddress`) and writes it like every other; no contract and no runner change.
  Without such a claim - a token pasted by hand, or no token any more after a logout - it takes the `email` the record keeps (`programEmail`, `program_address` of the tool; ADR-1882 as amended on 2026-12-24).
  Only a record that names neither has no address: its row says so with the step that repairs it (a new login under "Model access").
  While the writes are stopped (below), its row says instead only that the address is not stored, and promises nothing.
- Stopped: no client writes `subscription.address`; the writers above (`syncOrgAddresses` of `orgs.ts`, `addressWrites` of `addresses.ts` and the functions that called it) are removed from the web client, and the stored addresses are still read.
  A row of the reasons `admins`, `person` and `operators` says "Address not stored yet (subscription {id}) – a coming change stores it."
  A row of the reason `outside` says "Address not stored (pool subscription {id}) – the operator is no member of this organization, so its address cannot be stored here."
  The second program's login says "Address not stored (subscription {id}, {label} login)."
  The steps this section names for these reasons hold again only once addresses are stored again.
  The reasons `none`, `unverifiable` and `unloaded` keep their step (the reason `file` ended with the token files on 2026-12-27, ADR-538 section 5a).
- The hub checks the writer when it receives the event (Review 1 of the pull request, decision of 2026-12-23; `agent_hub.events.addresses`, check 6b of `agent_hub.events.store`, for every way into `hub.event`).
  The kind matrix says `org_member`, so a person who shares a record needs no admin; the hub narrows that to an author who may open the record its `ref` names in `hub.credential`:
  an active admin of the event's organization for a record that organization owns;
  the owner or an agent of the owner for a person's record, which includes the operator for a record of its pool;
  anything else - no subscription record under that ID, another organization's record, another author - is `403 forbidden`.
- The hub bounds a flood: one record holds at most 10 such events per organization scope (`ADDRESSES_PER_REF`, `403 forbidden` beyond; checked under the lock of the scope's head).
  A client writes only a missing or changed address, so a record needs a handful in its life, and the newest 5 pages of 1000 events a reader reads - the web and the agent tool alike - hold every trusted address of an organization with up to 500 subscriptions.
- The check costs one statement per request, whatever the number of events: the records of every `ref` of the request with their stored events per scope, read under the scope heads' locks (`agent_hub.events.addresses.RECORDS`).
  The audit rows of a request's events are appended at once after its last event (`append_audits`), so a request of 100 events stays within 100 ms at the hub (ADR-1191).
- Readers check the author once more as a second line: the newest verified event of a `ref` only from an active admin of the scope's organization by its verified log for a subscription the organization owns;
  the owner or an agent of the owner for a person's share;
  a holder of the platform role `operator` by the verified platform log for one of the pool.
  Whether a row is an organization's, a person's or the pool's the reader takes from the hub's `owner_id` (an organization the reader knows by ID, a person, none for the pool), as the grouping of ADR-754 does: for that fact the reader relies on the hub.
- Limit: the operator's pool also reaches organizations the operator is no member of.
  An organization's scope has no public key a non-member could seal to: its scope key is wrapped only for its members' identity keys (04-crypto.md section 6), and the hub takes an event only from a principal of the organization's verified log.
  So nobody can store the address of such a pool row there; the row says so with its ID and the step that works - an admin of the organization adds the platform operator as a member, and the operator's next visit of "My subscriptions" stores it (`address.missing.outside`).
  While the writes are stopped, it says that the operator is no member of the organization, so the address cannot be stored there.
  This is the task's decision of 2026-12-23, taken on the owner order's authority to decide open points; it is no owner decision.
- A pool row whose writer cannot be told - the verified platform log, which names the operators, could not be read - says that the address is not loaded, with the reload (`address.missing.unloaded`).
- A read of the addresses that fails stays failed: its rows say that the address is not loaded, with the reload (`address.missing.unloaded`), never that it is not stored.
- Display, one rule for the web and the agent tool: every place that names a subscription uses one function - in the web `subscriptionNames` of `web/src/ui/subscriptions/texts.ts`, in the agent tool `agent_platform/subaddresses.py` (`subscriptions list`, `summary`, `usage`, `session show`, `task usage`).
  The address is the title; an own name, "own sessions" or the second program is its second line; never an owner's member name and never a placeholder.
  Where no address can be shown the title says exactly that with the subscription's ID and the step that repairs it (which admin, owner or operator opens "My subscriptions", a new login of a record that names none or of the second program, a reload).
  While the writes are stopped (above), a row of the reasons `admins`, `person`, `operators` and `outside` and the second program's login names no step: it says the sentence of its reason in the list above.
- A subscription of the operator's pool in an organization the operator is no member of keeps an explicit sentence (the task's decision of 2026-12-23, above): it names the step that works there, never "the operator opens My subscriptions", which cannot store it.
  While the writes are stopped, it says that the operator is no member of the organization, so the address cannot be stored there.

### 6c. Amended 2026-12-23 (second amendment): the address travels sealed in the record

The reviews of the pull request of section 6b (#2260) found that an org-scope event is the wrong carrier: every reader pages the scope's events and checks their authors again, a flood needs a bound per record, the web keeps an address book across the page, and the agent tool repeats all of it.
The design of this amendment (the task's decision of 2026-12-23 for #2312, settled by the person running the task) carries the address with the record instead.

- Data: a subscription record carries its address sealed for exactly the people who may see a row of it, one sealed address per record and organization, sealed with that organization's member-readable scope key (`OK_e`, 04-crypto.md section 4.4d: `k_sa = HKDF(OK_e, P || "subscription-address")`, the additional data binds organization, epoch and record).
  The owner reads the address in the record itself.
  The hub stores the sealed text in the append-only table `hub.subscription_address` (migration `20261223200000_subscription_address`; the current address of a pair is its newest row) and never sees the address (KM-36 holds).
- Reads, no extra request: the address comes with each row in the answers that already list the rows - `shared` of `GET /v1/me/subscriptions`, the served subscriptions of a session (`GET /v1/sessions/{id}` and the consumption of a task), and `GET /v1/orgs/{org}/subscriptions?records=sealed` for an admin.
  Each row carries it as `address`: `{sealed: {org_id, epoch, sealed}, missing: null}` or `{sealed: null, missing: <reason>}`.
  An answer reads the addresses of all its rows together, never with a statement or a request per row.
  How many statements each read takes at most, and when it takes fewer, stands in one place: "Reads" in the docstring of `agent_hub.subscriptions.addresses`.
  The caller's own records come with `own_addresses` (their stored addresses and the organizations an address is due in).
  The summary needs none: its rows of other owners take the address of their row of the list, and the owner's own login of the second program takes its address from its opened own record (`ownProgramAddress` of the web, `subaddresses.own_program` of the agent tool), never from an address stored for the members.
- Writers (`PUT /v1/subscriptions/{id}/addresses`, one request per record with one sealed address per organization): the owner's client for a person's record (its due organizations: every organization the owner is an active member of), an active admin's client for a record its organization owns, both after they opened the record.
  The hub takes only target organizations under their current epoch (`agent_hub.subscriptions.addresses.write`).
  The web writes on the owner's visit of "My subscriptions" (`syncOwnAddresses`) and on an admin's (`syncOrgAddresses`, from the one answer of `?records=sealed`); the agent tool writes with `agent-platform subscriptions addresses [--org <org_id>]`.
  Every writer compares each stored address of a record it opened with the record and writes the organizations where an address is due or where the stored one opens to another address (`addressWrites` of the web, `subaddresses.store` of the agent tool).
  Renewals, re-seals and the unattended login keep the stored addresses unchanged: they write the record, never this table (`src/agent_hub/subscriptions/routes.py:481-501`, `src/agent_runner/credentials/subscriptions.py:21-30`).
  Every write names the record version its writer opened (`version`) and that record's signature (`sig`), and the hub refuses a write whose version or signature is not the stored record's with `409 version_conflict`, so a write that read the record before a login with a new account never restores the former account's address; the writer loads again.
  That version is the one in the signed header of the record the writer verified and opened, never `version` of the entry in `own_addresses` or `addresses`, which is the version the hub observed, for information only.
  The hub reads those entries and the records in separate statements, so a login between them names a newer version beside the older record.
  The signature tells apart a record deleted and created again under the same ID and version (a caller names the ID of a new record, and its versions start at 1 again), so a delayed write or clear never reaches the new record.
  The deletion of a record (`DELETE /v1/subscriptions/{id}`, `DELETE /v1/me/credentials/{kind}`) ends its stored addresses as well (`addresses.clear_for_login`), in its transaction, for the ID of the record the deletion removed and only once the deletion holds that row, so a write that held the record first is seen and ended.
  A record created under an ID that already has stored addresses (`PUT /v1/subscriptions/{id}` and `PUT /v1/me/credentials/{kind}` for a new record) ends them in the transaction of its creation (`agent_hub.credentials.records._created_under`), so a new record never inherits the address of a former one under the same ID.
  Only a record whose body passes exactly its contract (`contracts/credentials/claude_subscription.json` or `openai_subscription.json`) under the signed kind the writer expects enters the writer's records.
  Each client checks it in one check derived from every constraint of the contract: no unknown field, every required field, and each field's type, enum (never coerced), pattern, length, time form and number of items (`subscriptions.contract_body` and `credentials.valid_program_subscription` of the agent tool, `isSubscriptionRecord` and `isProgramSubscriptionBody` of the web).
  One invalid fixture per constraint of both contracts (`contracts/fixtures/credentials/`, named by the constraint) drives one test per client on the owner's and the organization's path; a constraint without its fixture fails `tests/platform/tool/test_subscriptions.py`.
  Each check also decides every fixture of the first program's contract in a direct test, since the opener's lenient check refuses some invalid bodies before the writers see them.
  `use.orgs` names each organization at most once (`uniqueItems`), so neither check admits a record that repeats one: with `email` null it would end a stored address, and an edit of it in the web would drop its use.
  The trace of a write is its rows of `hub.subscription_address` (append-only, with author and time); its audit is the request pipeline's generic row `request.write` (`agent_hub/audit/generic_routes.py`, ADR-063 section 1).
  The agent tool's other operations keep the lenient `valid_body`, which keeps the fields of a later version.
  A body that does not pass is never written, so it never ends a stored address.
  The hub takes the write under the share locks of the organizations' rows and of the record's row, so a write and a login, an upload or a change of an organization's members or epochs never interleave.
  A writer whose verified record names no address writes the organization with `sealed` null, which ends the stored address with a cleared row; a record that does not verify or open is never written.
  That cleared row names the reason `absent` and the record version it ends, so the address is not due again before a later version.
  A request names at most 50 addresses; a writer whose record is due in more organizations writes it in several requests, and a refused record never stops the others.
  A stored address the write names again unchanged is not appended again (`unchanged` of the answer).
  Unchanged means the same sealed text of the same record version under the same epoch; a new sealing of the same version and epoch is written, because the hub cannot read whether the stored text opens or names the record's address.
  A refused later request of a record keeps the organizations the earlier requests stored: the agent tool names them in `written` and the refusal with the other organizations in `skipped`.
  An organization whose current key or verified log the web lost between choosing the organizations and sending them is named `unwritable` with the record, as one the web never held a key of.
  The deletion of a record, the creation of one under a retired ID and a login with a new account also clear a row that ended an address as `absent`, so a record created again under the same ID and version is due again.
- Limit 1 (until section 6d) - a person's login with a new account: the login (`claude.login` with `request_id`) runs on a platform device (`src/agent_hub/subscriptions/routes.py:520-525`), which holds no member key.
  A device reads an organization's scope only while a workgroup of it is assigned to it (`src/agent_hub/log/state.py:287-288`), and from P7 of ADR-538 a runner of the platform holds no organization scope at all (`docs/platform/key-model.md:383`).
  So the device cannot seal the new address.
  The hub clears the stored addresses of that record in the same transaction as the record's write (`addresses.clear_for_login`, `src/agent_hub/subscriptions/routes.py:541-544`), and the owner's client - an admin's for an organization's record - writes the new ones, one per organization, in one request with its next visit.
  The same clear runs when a device stores a login of the primary record of a subscription kind - a person's or an organization's `claude_subscription` or `openai_subscription` - while it answers a request (`PUT /v1/device/credentials/{owner}/{kind}`, `src/agent_hub/credentials/routes.py:474-477`); its renewal keeps the addresses.
  Until then the row says why with its ID and the repair (`admins_login`, `owner_login`), never the former account's address.
  The clear runs only when the login stored a new version: a repeat of a login already stored clears nothing.
  The owner's own upload of the primary record (`PUT /v1/me/credentials/{kind}`) clears the same way when it names another account than the stored version, or none, and keeps the addresses for the same account.
  Since 2026-12-27 the second program's record (`openai_subscription`) names its account too (`account_ref`, [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md)), so it follows the same rule; before, every new version the owner uploaded cleared its addresses.
  A repeat of the stored bytes keeps them.
- Limit 2 (until section 6d) - the operator's pool in an organization without an operator member: such an organization's scope key is wrapped only for its members, so nobody who opens the record can seal for it; the row stays without an address and says so with its ID and the step that works (`outside`: an admin of the organization adds a platform operator as a member, whose next visit stores it).
- Existing records get their addresses once: an admin runs `agent-platform subscriptions addresses --org <org_id>` for the organization's records (or opens "My subscriptions"); a person's own records are filled by the person's client on the next visit or by `agent-platform subscriptions addresses`.
  The central executor is no writer in this change: renewals keep the addresses, and an organization's records are written by its admins' clients.
  Since section 6d it is the writer, and these steps are needed only where an organization's own devices keep the platform out.
- The reasons a row names, each with the subscription's ID and a repair that works, in German, English and the agent tool (`subscriptions.address.missing.*`, `agent_platform/subaddresses.MISSING`): the hub's `admins`, `owner`, `admins_login`, `owner_login`, `outside`.
  The reader adds `unopened` (a sealed address that does not open with the key), `unloaded` (an answer without the address, or a key of the organization the reader does not hold), `none`, `unverifiable`, `program` and `gone` (no longer in the reader's list); until 2026-12-27 also `file` (a token file).
  The agent tool names its own command where the page names a visit or a reload.
  The hub also names `absent`: the record's verified login names no address, for example a setup token, and the owner's next login with the account's login stores one.
  The hub decides the reason over the organizations the record's owner may write for: an address stored while a pool's owner was a member of an organization the owner left is never shown there, and the row says `outside`, also while another operator is a member.
  Such a row's step is a support request naming the ID, so that the owning operator becomes a member, because only that operator opens the record.
  A served subscription of a session keeps the owner at the use after a transfer, but its reason goes by the present holder: `admins` when the session's organization holds it now, `owner` when an active member of it does, each with its form after a login.
  Any other holder - another organization, a person outside - gives `outside`, whose sentence says only that the subscription belongs to nobody in this organization; the answer never names the present holder.
  An address stored for the session's organization before the transfer stays readable there until a login with a new account clears it.
  The agent tool names an organization in an admin's step for `admins` and `admins_login` only when it holds the subscription now: the session's organization.
  For `unopened` the hub gives no reason, so the tool names the organization that held it at the use, and only when the address is sealed for that very organization.
  Else the placeholder `<org_id>` stands there, never a person's ID.
  With section 6e only the stored address of these lines still applies: a served subscription without one is no entry of the session, so no answer names a reason or a holder.
  A row never names both an address and a reason: `subscription_address` holds exactly one of `sealed` and `missing`.
  The summary rows of the agent tool and of its history carry the reason as `address_missing` beside `title`.
  Where the token of a second-program login cannot be decoded and the agent tool takes the `email` the record keeps, its answers name that as `address_fallback` with the reason `token_unreadable` (`subaddresses.address_fallback`); a logged-out login has no token and names none.
- Visible ID, a justified deviation from C9 of [ADR-796](796-calm-pages.md) (also on its sub-pages of C4): a row without an address shows its subscription's ID in the sentence, because the ID is the one fact that tells two such rows apart and the repair (an admin's or the owner's command, a support request) names it; the copy control stays beside the title.
  `web/tests/core/names-class.test.ts` lists each of these sentences in `ID_MESSAGES`.
- Removed: the event kind `subscription.address` and everything around it - the hub's writer check and bound (`agent_hub.events.addresses`), the paged reads and the address book of the web (`web/src/ui/subscriptions/addressBook.ts`) and of the agent tool (`Account.subscription_addresses`).
  The kind is gone from the contracts, the enums, the vectors and the kind tables of the hub, the runner's copy and the web.
  Stored events of the kind stay in `hub.event`, which is append-only (E-66); the hub refuses the kind for every new write and every read that names it (`kind_not_allowed`), and a reader that meets one in an unfiltered read refuses it as every event of a kind it does not know (E3) and goes on.
  Their addresses are not carried over: the hub cannot open them to seal them in the new form, and the writers above store each address anew.
- The stop of section 6b ends with this amendment: its rows' sentences without a step give way to the reasons above with their steps, because the writers above store the addresses in the record.
  What the stop kept stays: every subscription search keeps its text in the page's state (`localSearch`, ADR-796), and no client writes the removed kind.
- Performance (ADR-1191): every new or changed statement is one indexed statement, and the write is one insert.
  Which index each read uses stands under "Reads" in the docstring of `agent_hub.subscriptions.addresses`.
  `tests/platform/hub/subscriptions/test_subscription_address.py` measures `GET /v1/me/subscriptions`, `GET /v1/orgs/{org}/subscriptions?records=sealed` and `PUT /v1/subscriptions/{id}/addresses` as routes, every single request within 100 ms.
  It measures `PUT /v1/device/subscriptions/{id}`, `PUT /v1/device/credentials/{owner}/{kind}` and `GET /v1/sessions/{id}` statement by statement only: the clear of a login (`addresses.clear_for_login`) and the statements of `annotate` for the most entries one session serves, each within 100 ms.
  The figures come from the timing job of `platform-runner`, which a person starts.
  The current address of a record and organization is read from `hub.subscription_address_head` (migration `20261224090137_subscription_address_head`), one row per pair kept by an insert trigger of the history, on its primary key; no read scans the history of a pair.
  The write takes the organizations' rows and the record's row on their primary keys, then one insert; the clear of a login one insert from the head on its primary key.

### 6d. Amended 2026-12-27: every subscription shows its address and the outcome of its measurement

Section 6e, decided later the same day, makes the address a part of the record's creation; what this section says of a row without an address no longer holds.

The owner decided on 2026-12-27 that every subscription shows its e-mail address without exception and that no subscription exists without a measurement.
It holds for both agent programs and for every record of an owner alike, in every answer, in the agent tool and on every page.

**The address is stored by the device that measures the subscription.**

- That device opens each record of its owner anyway, and it holds the scope key of each organization it is assigned in, since only an assigned device is elected (section 6).
  So Limit 1 of section 6c rested on a login device without a member key, which the central executor is not; no key is given to anyone new.
- It asks the hub what is due (`GET /v1/device/subscription-addresses?owner_id=`) when it holds a new version of a record and every 900 seconds, and writes with `PUT /v1/device/subscriptions/{id}/addresses` (`agent_runner.quota.addresses`).
  The hub admits only the device that measures the owner now, and checks target, epoch, version and signature as for a client (`addresses.write_measured`).
- The writer runs at the start of a round, before the readings, so a new record has its address when it is first listed.
- Targets are those of section 6c and, for a record of the operator's pool, every organization the verified platform log grants the pool (`addresses.reach`).
  That ends Limit 2: a pool record needs no operator who is a member, and a stored address is shown whoever its owner is a member with.
- A record of the first program that names no address, a setup token, is asked for at the provider's profile with its own token.
  A login of the second program names its address in its access token, which the login now also stores in the record.
- The device writes, and is told of, only the organizations it is an active, assigned device of (`held_by`).
  Another organization of the same person or of the pool keeps its addresses to its own devices and clients.
- A client never ends an address the device stored for the version the client opened; the owner's and the admins' clients read a stored address where their opened record names none.
- The AI value overview and its settings carry the `address` of each subscription as well: an admin's own list does not hold every record that served the organization.
- Where an organization's own devices keep the platform out, a client stores the address; until then the organization does not see the row (section 6e).

**A subscription is listed only with the outcome of its measurement.**

- An outcome is a reading, a refused reading (`unreadable`) or a failure with its cause and time (`hub.subscription_failure`, `agent_hub.subscriptions.outcomes`).
  The state "not measured yet" is gone from the model, the API, the agent tool and the pages.
- Every list, count and figure reads the one rule `outcomes.HAS_OUTCOME`; a record without an outcome is in none of them.
  The routes by a record's ID serve it from its creation, so a login, its check and its removal never wait.
- The device reads a new record right after its login ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md), amendment of 2026-12-27) and reports why when it got no reading: `rate_limited`, `unreachable`, `provider_error`, `invalid_answer`, `no_windows`, `unopened` or `no_login`.
- A record no device reported about within two minutes of its last change gets the hub's cause `no_device` (job `subscriptions.outcomes`), so none stays out of sight.
- A failure never hides a reading: a record that has one keeps showing it with its time, the failure of a later measurement stands beside it, and the next reading ends the failure.
  The state and every count stay by the reading.
- The reading of a person's own record of the first program is kept with its owner, so a new record deletes what the one before left there: neither its reading nor its refusal is an outcome of the new one (`outcomes.forget`).
- A reading, a refusal or a failure about the record before the stored one changes nothing (`outcomes.of_former`): it waited in a device's outbox while its record was removed, moved to another owner or given a use of its own.
  This holds for both programs, for a report that names no record and for one about a record stored again under the same ID.
- Which record a report is about is said by the record the device read: `read_copy` names its ID and its signature, towards a hub whose state carries `subscriptions.read_copies`.
  Every stored version has a signature of its own, so no clock and no version decides: another ID is of the former record, the stored signature never is.
  An earlier version counts while its record was not removed since; the hub finds it in its kept rows by the signature (index `row_history_credential_sig`).
- The hub decides this once per report: a dropped one ends no limit of the access either (`ItemContext.dropped`).
- The readings of the model relay name the record whose token was sent as well, at most one per minute and login.
- A device keeps nothing of a login for another one stored under the same ID after its removal, although both begin at version 1: a refusal, a need, a wait after a failed renewal, the account and the unknown address each belong to one signature (`agent_runner.quota.replaced`).
  Only the wait the usage endpoint demanded stays, since it is about the device's requests.
- A word that a device could not open a record (`unopened`) carries no copy, so its time decides: one from before the stored record was created is dropped.
- Every item names the time its own record was read, not the start of the round (`quota.reading`), so a login stored during a round is not older than its reading.
- For an older runner the time decides: a report from before the stored record was created is dropped when there was a record before it.
  A first record has none before it, and a reading that names the account of the stored login counts whatever its time.
  Any other early report of an older runner may be about either record, so it is dropped, and the next measurement counts, at the latest after 900 s.
- The clock of an older runner's device may run fast, so its late reading of the former record can look newer than the new login.
  Up to 120 s after the creation of the stored record a reading that names another account than the hub knows of that record is therefore of the former one as well.
  Not after that: a wrong naming would hold back every later reading.
  A late report of an older runner that names no account, or of a clock further off, still counts, and the next measurement replaces it.
- While the owner holds no record a report could be about, it changes nothing when there was one before: the hub has no row to lock, so a login stored right after would find it as its own outcome.
- A renewal that waits for its write by ID is kept while its record is the primary one, for both programs: the hub takes no such write, and the row is the only copy of the new refresh token.
- The question for the record before reads the index `row_history_credential_former` of the removed, moved and formerly primary records, so its cost does not grow with the renewals of a login.
  A moved record counts only when it was the primary one before the move; a moved further record is no reason to drop a report.
- Rejected: correcting a device's clock by the time of its signed push.
  It has a resolution of one second and says nothing about a round that began before the login was stored.
- A reading that ends a failure while a list is read leaves no row with neither: the failures are read before the readings, and a row without both is left out.
  The same holds for the shared rows and their figures: a subscription its owner removes or replaces while they are read leaves no row.
- Rejected: a login that completes only with the first reading.
  It would hold the request of the login on the provider's answer, a failed measurement would fail a login that worked, and records that come by a transfer or an upload have no login that could wait.
- Rejected: showing the record at once with a state "being measured", which is the removed state under another name.
- The measurement runs on the device, never in a request; the hub adds one indexed probe per record to the statements that list records.
- At deployment the central executor starts anew and holds no schedule, so its first round reads every record, also those that never had a reading; the job names the rest.
- Compatibility: the device state announces both with `subscriptions.outcomes` true.
  It is a field of its own and no level of `subscriptions.api`, because the levels above 6 end while the switch `multi_agent` is off and this holds for both programs.
  A runner that does not know it reports readings only, and its owner's records without one show `no_device`; a hub that does not send it gets neither failures nor addresses.
- Consequence for a rotation of `OCK`: it names every record of the organization, so a rotation started within the first seconds of a new record is refused with `version_conflict` and is started again.

### 6e. Amended 2026-12-27 (second amendment): no subscription without its address

The owner decided on 2026-12-27 that a subscription without its stored e-mail address is technically impossible, for both agent programs and every way a subscription comes into being.
This section replaces every sentence of sections 6c and 6d that names a missing address, its reasons or a later step that stores it.

**The address is part of the record.**

- `hub.credential` holds `address` and `address_epoch` beside the sealed record: the address sealed under the owner's credential key (`CK` of a person, `OCK` of an organization), the key the writer seals the record itself with.
  So every writer that can create a record can seal its address, and no key is given to anyone new.
  The key is derived for this one use and the additional data binds owner, epoch and record (04-crypto.md section 4.4d); the hub stores a text of a fixed length and learns nothing.
- A CHECK constraint refuses a record of either subscription kind without it, whichever code writes it.
  Only records from before the migration are marked `address_legacy`; a trigger refuses the mark on every other record except to the table's owner, who restores a backup, and a stored address ends it for good.
- A write that creates a record, stores a login or moves a record to another owner names `address`; without it the hub answers `400 request_invalid` with the pointer `/address` and the reason `address_required`, and stores nothing.
  Renewals and re-seals are the same account and keep the stored one.
- The clients ask for the account's address before they create a record, and a device refuses a login whose account names none.
  The hub cannot read whether the sealed text is the account's address; the writers, which open it, check that.

**The members read it from the same step.**

- The same request carries `addresses`, one per organization, sealed under its member-readable scope key as in section 6c, and the hub stores them in the transaction of the record.
  They are required for the owning organization and for every organization the write newly releases the record to.
- An organization sees a record of another owner only from the moment its address is stored for that organization.
  This holds for the lists, the counts, the usage and the served subscriptions of a session alike, so no reader ever meets a row without its address.
- A login with a new account replaces the addresses in its own transaction; in an organization the device holds no key of, the row is out of sight until an address is stored there.
- The answers name `address` as the sealed address alone: the field `missing`, its reasons, their texts and every label in place of an address are gone.

**Records from before.**

- Every record from before starts with the mark, also one whose addresses are stored for organizations, because only a holder of the owner's key can seal `address`; the measuring device does so for every marked record in its first round.
  Where the record names no address the device asks the provider with the record's own login.
- A marked record without an address whose login needs a person is in no list, count or figure from the start of the new hub; the address its body names brings it back with the device's first round.
- When neither the record nor the provider names an address, the record stays with its name, use and history, and its owner is told to log it in again: with the need of its token when its login has ended, else with the cause `address_unknown` (blocker `manual`).
  The job `subscriptions.addresses` tells the owner of each such record once that it left the lists, also when an earlier notification named the same blocker.
  A login that works keeps serving its sessions; the record is listed once the next login stored the address.
- An address sealed under an older epoch of the owner's key is opened with that epoch's key and sealed again, so a rotation never makes a record nameless, whatever became of its login.

**A login that never completed.**

- A record that holds no login and nothing a login left is no subscription (`login_incomplete`): it is in no list from the device's report on.
  The job `subscriptions.unfinished` removes it, with the audit row `credential.delete` of the hub, within seconds once it is 30 minutes old: twice the 15 minutes a login request lives, so no login can fill it any more.
- The device reports only the fact, in the round it opened the record and every 900 s while it lasts; the 30 minutes and the removal are the hub's, by its own time ([E-76](../KONZEPT.md#e-76)).
  Before each report it reads the record from the hub again, so a report never rests on a copy of a record that was deleted and stored again since.
- The removal is a recorded exception to [E-66](../KONZEPT.md#e-66) (addition of 2026-12-27).
- A login that completed is never one, also after it ended or was refused: nothing it left is ever removed by the platform.
  Only the first version of a record proves that no login completed; one that was written again since - for example by the withdrawal of a pool secret - stays.
- `login_incomplete` holds for every record, not only a marked one, and names the ID and the version of the record the device opened: the hub removes that version alone, so a login stored meanwhile stays.
  A provider that does not answer, or a record the device cannot open, is never a reason to remove one.
- An owner may remove a record and store a login under the same ID and version again, so a late report may be about the record before.
  A report changes nothing (`agent_hub.subscriptions.need.counts`) when it is not later than the last write of the record, stamped more than 120 s in the hub's future, or about a record the hub holds a reading of that worked, whichever of the two is newer.
  The job checks that again under its lock and also needs a report more than 120 s later than the last write.
  No removal rests on the time a report names: the device's clock may have run ahead when it made the report and be right when it sends it.
  It rests on what the hub itself knows: the kept report names the stored version, so the hub received it after that version was written; no record of the ID was removed before, the only way a version comes back; and no reading of the record worked.
- A reading that worked ends the report, whatever the time of either and for both programs, so the record is listed again at once.
  Each pass of the job first ends the kept reports that count no more, also those an earlier hub kept, since a device tells only once that such a need ended.
  A report about a record whose ID was removed before changes nothing whatever its time, by the history row every removal leaves: a runner that does not read the record again before each report may judge its copy of the one before, also after a restart.
  A login that never completes under such an ID is therefore never removed by the platform; it stays listed as a record without a login until its owner logs it in or removes it.
- A device that finds such a login in place of the record it judged reads its quota in the same round and reports no missing login for it.
  A read of the record that failed is tried again after 30, 60, 120 and 240 s, then every 900 s, since each try of a refused record leaves an audit row.
- The job `subscriptions.addresses` logs the ID of each record that still has no address and their count, never an address.

**Rejected.**

- A check in the routes alone: a later writer could forget it.
- An address the hub can read: it would end KM-36, by which the hub never sees the address.
- A login that is stored first and gets its address by the measuring device: that is the gap this section removes.
- Keeping a record whose login never completed as "login needed": it would be a subscription nobody can name.
- Removing a record whose login completed and has ended while nobody names its account: it would cost its owner the name, use and history that one login brings back.

### 6f. Amended 2026-12-27 (third amendment): a refused reading is a need, not a missing measurement

A record whose usage reading the provider refused was shown as not measured and as usable, named no need to the people it is shared with, and was not read again for 24 hours.

- **The hub keeps a need for every refused reading.**
  Where the measuring device names none of its own, the hub stores the cause `unreadable` with the blocker `manual` in `hub.subscription_need`.
  `since` is the first refusal and does not move with later readings; the owner, or every admin of the owning organization, is told once (`subscription.attention`), and the first reading that works ends it.
  This holds for both agent programs.
- **It is not usable in any list, state or count.**
  `state` and `fable_state` say not usable without a release, the summary says `other`, has no figure for it and does not count it as usable.
- **Everybody who sees the record sees the need.**
  `shared` of `GET /v1/me/subscriptions` carries `need` as the owner reads it.
  Only the owner is asked to act: `owner_requests` of another reader does not name it, because only the owner can log it in.
- **The device keeps reading it.**
  The pause of 24 hours after a refusal is gone; a refused record is read again in its normal rounds (05-runner.md section 10.6).
- **The choice of a session's access is unchanged.**
  A refused usage reading does not prove that sessions fail, so the cause `unreadable` alone does not exclude the record: it has no figure and ranks last ([ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 4).
  A need for a login that the device names, or a request the provider refuses, excludes it as before.

Rejected: showing the last figure that was measured beside a refused reading, because sessions on other devices change it and nobody could tell how much is left.

### 6g. Amended 2026-12-29: what is measured of a subscription is kept with its record

The owner decided on 2026-12-27 that there is no primary subscription: every subscription is an equal record with its own ID.
Until now the hub kept the reading, the refusal and the observed limit of a person's primary first-program record by its owner (`quota_snapshot`, `quota_unreadable`, `quota_limit`), and those of every other record with the record.

- **One place.** `subscription_quota` holds the newest reading or refusal of every record of both programs, a person's and an organization's, with the time since when it is refused; `subscription_limit` holds its latest observed limit.
  `subscription_need` and `subscription_failure` name the record already.
- **A report names its record.** One without `subscription_id`, from an older runner, is about the owner's one record that runner reads; the hub resolves it once and keeps the reading under the ID.
  One that names the primary record by its ID is kept like every other one; it was dropped before.
- **A reading replaces the one before it as a whole.** The former table kept each window by its own newest fetch, so a window an account no longer has stayed in `GET /v1/me/quotas`.
- **Another use moves nothing.** When a record stops being the primary one, its reading, refusal, limit and need stay where they are; only the marks under the owner's access key are carried to the record's.
- **Data.** The migration `20261229001031_subscription_state_by_record` copies the former rows to the record they are about and removes none.
  A row that was measured before the stored record was created is about the one before it and is never copied; it stays in its table.
  Of a first record this leaves out the reading of a device whose clock runs behind, until its next measurement (at most 15 minutes).
  The migration does not ask the kept rows (`row_history`) whether there was a record before: their index for that is built after its transaction when one run applies both files.
- **Locks.** The migration takes the locks of the three former tables and of `subscription_quota` all at once, trying for at most 60 s without holding anybody up, and else ends without a change.
  From then to the commit the writers of these tables and the readers of `subscription_quota` wait; in that time it reads a few rows by primary key per person who has one.
- **Rollout and rollback.** The previous hub runs on the schema unchanged and writes the former tables; triggers copy what it writes to the record.
  After a rollback it shows a person's own first-program subscription as it last stored it itself, until the next measurement (at most 15 minutes).
  A later release removes the triggers and the three tables.
- **Clients.** Every answer keeps its form, and no runner or tool has to change.

Rejected: writing both places for the time after a rollback, because every measurement would cost twice the writes for a state one measurement repairs.

### 6h. Amended 2026-12-29: a central limit names its record

The hub keeps the limits it makes of refusals (`access_limit`, [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 6).
Those of a further subscription stand under the record's ID, those of the subscription an order without an ID means under `own:<owner>` or `own:<family>:<owner>`.

- **The record beside the key.** `access_limit.credential_id` names the record a limit under an owner's key holds for, for both programs, a person and an organization.
  Whoever asks about a record asks by its ID and finds what is kept under either (`agent_hub.models.limits`): the decision and its choices, the lists, the summary, the history, the measurements and what follows a reading.
  A list of the ended limits therefore shows those of this record alone, no longer those of a record the owner held before it.
- **The owner's key stays where it names an order.** That is the key a runner's facts are written under, the live sessions of an order without an ID, and the end of the blocks by a new login, which also ends those of the record it replaces.
- **The database keeps it.** A trigger names the record of a new limit; two on the records move the open limits when another record becomes the one the key means, or a record is it no more.
  So an open limit is found by the key exactly when it is found by the record, whichever version of the hub wrote either.
- **No limit begins, ends or changes.** The migration `20261229003400_access_limit_by_record` only fills the column; the keys stay.
  The previous hub reads and ends the same rows, during a rollout and after a rollback.
  Of the ended limits those from before the record was created name none, since they may be of the record before it.
- **Locks.** The migration takes `access_limit` and `credential` at once or neither, for at most 60 s without holding anybody up; from then to the commit both wait.
  It reads the rows of the owners' keys by index, and builds the indexes of the column afterwards without a lock.
- **An order keeps its form.** `own` without an ID stays what a runner opens, so the key of an observation and of an order stays what it was; it is a fact of the order, not the state of a record.

Rejected: writing the ID into `access_key`, because the previous hub would no longer find the limit and would place sessions on a used-up or refused subscription.
Rejected: a second row under the ID, because each end would have to be made twice.

### 6i. Amended 2026-12-29: the quotas of a person name every own record

`GET /v1/me/quotas` and the `own` part of `GET /v1/orgs/{org}/quotas` showed one record: the first program's one a form without an ID means.
A person with two subscriptions, or with one of the second program alone, did not see the others there.

- **A list by record ID.** Both answers hold `subscriptions`: one entry per own record of both programs with its ID, its provider, its windows, since when its reading is refused, and its latest observed limit.
  Both programs have the same form, and the order is by the ID, so no record stands first for being the primary one.
- **A figure belongs to its record.** It is read by the record's ID alone and is removed with the record, so no entry shows a figure of a former or another one.
  A record without a reading has no windows; nothing is estimated.
- **The records of "My subscriptions".** A record that list does not show yet (section 6d) is not here either.
- **One read.** One statement reads the records of the owner by index with the reading and the limit of each by primary key, for at most 401 records; there is none per record.
- **Older clients and hubs.** The fields of before keep their meaning and stay for older clients.
  The web client and the tool read the list, and from a hub without it the fields of before, as the one subscription they are about, without an ID.

Rejected: changing the fields of before to another record or to a sum, because an older client would show a figure without saying of which subscription.
Rejected: a page of its own for the list, because its bound is small and "My subscriptions" has the pages.

### 7. Performance

- Every new route reads or writes one job, one item or one record by key with an index, within 100 ms (ADR-1191); the list of a job is bounded by the at most 200 further records of one agent program an owner holds (`MAX_SUBSCRIPTIONS`, counted per program since the owner decision of 2026-12-24, ADR-1882).
  A new job reads its up to 200 records and the rollback's condition in two statements, not one per record.
- `tests/platform/hub/subscriptions/test_org_owned_timing.py` measures every new route and the routes before this ADR whose statements it extends (`GET /v1/subscriptions/{id}` and its limits, `PUT` and `DELETE /v1/subscriptions/{id}`, `PUT /v1/device/subscriptions/{id}`, `POST /v1/device-requests`, the attention summary) at that bound.
- The bulk work is client-side, one request per item, with its status through the Agent API.
- The web client reads only the Agent API.

## Consequences

- KM-35 changes: an organization's `cred` scope has the active admins and their agents as readers, not only devices; since 2026-12-21 the only device readers are the central executors (section 6 "Amended 2026-12-21", which amends KM-35 for an organization's `cred` scope).
  Every admin can read every company record of the organization as well, the company GitHub records included.
- The admins' clients, and every device they use, hold the tokens and mailboxes of every subscription of the organization in clear while they use them.
- A removed admin keeps what it read before the rotation, as every removed reader of every scope.

## Owner decision of 2026-12-21 on the company records

- The owner decided on 2026-12-21 for option A: every admin of DFX may also read the company GitHub records sealed under DFX's credential key.
- So the organization's `cred` scope stays one key for its company records and its subscriptions; no scope of its own for subscriptions.

## Owner decision of 2026-12-23 on the KAS login (answers the open question)

The open question of this ADR - whether the KAS login of the mail provider (`credentials set-kas`, until then a record of a user) moves to the organization too - is answered **yes**; the recommendation "not now" is replaced.
The owner decided on 2026-12-23:

- An active admin of an organization has access to everything of that organization, the KAS login of the mail provider included, without a grant per person.
- The KAS login is a login of the company, not of a person: an organization is the only owner of a `kas` record.

What follows (the details in [ADR-418](418-subscription-mailboxes-from-kas.md), section "Amendment of 2026-12-23"):

- An organization owns at most one `kas` record, its primary record of the kind, sealed under `OCK` with the readers, the right `org:admin` and the `404` rule of this ADR; the migration `20261224120548_org_kas` widens `credential_org_check` for it.
  The hub keeps no stored verdict for it (section 2's verdict places sessions on subscriptions, and no session uses the `kas` record); the clients, the tool and the web, verify its author with the rule of a former reader of ADR-418.
  No device reads it: the device routes serve an organization only its records of `records.ORG_PRIMARY_KINDS`.
- Every active admin stores, replaces, reads and removes it (`/v1/orgs/{org}/kas`); the password is shown only to the person's own identity, and each reveal is audited without the value (`credential.reveal`).
- A user's `kas` record from before moves to the organization without the password being typed again (`POST /v1/orgs/{org}/kas/move`, one statement); until it is moved it stays readable, deletable and rotated with the user's `CK`.
- The rotation of `OCK` (section 2) seals the organization's `kas` record again with every other record, all or nothing: `GET /v1/orgs/{org}/subscriptions` lists it among `program_records`, and `POST /v1/orgs/{org}/credentials/rotate` takes one record more.
  A `kas` record whose author left the organization still opens for the remaining admins under the newest epoch (the rule of a former admin, ADR-418), so it does not block the rotation of an updated tool; a tool from before blocks on it, so `org_kas` is switched on only after the tools are updated.
  That holds only while the current epoch of `OCK` was made by an admin who stays.
  When the admin who left also made that epoch (in a new organization the admin's first `set-kas` makes epoch 1), the remaining admins hold no key of it (`org_key_missing`) and cannot rotate (see "Open questions").
  A company GitHub record makes a new epoch of `OCK` with its own write (section 2 above: "unlike a company GitHub record") and seals no other record again, which would leave such a `kas` record under an epoch below the newest one.
  So while the `kas` record's author is no reader of `OCK` any more, the hub refuses that write with `409 conflict` `org_rotate_first` and stores nothing, and an admin who stays rotates first (ADR-418, "The author of the organization's record: a former reader").
- Never to a session (the owner's order of 2026-12-23): an admin's agent is a reader of `OCK` (section 2), so the key cannot keep the KAS login from the hosted orchestrator or a session's agent; the hub's routes do, and such an agent never receives the sealed record.
  Every route of `/v1/orgs/{org}/kas` answers an agent paired to a session (`agents.scope.session_paired`), after the `404` rule, `403 forbidden` `human_only`; `GET /v1/orgs/{org}/subscriptions` leaves the `kas` item out of `program_records` for it.
  Its rotation of `OCK` is `403 forbidden` `human_only` while the organization holds its `kas` record, since a rotation must carry every record; without one it rotates as before (ADR-418, "Never to a session").
- Behind the switch `org_kas` (`src/agent_hub/features.json`), which works together with `org_subscriptions`; the key rule needs no switch, as in section 2.

## Open questions for the owner

The KAS login is answered above.
Found on 2026-12-23 (#2192, Review 2), open:

- **The admin who made an epoch of `OCK` leaves**:
  a wrap of the organization's `cred` scope counts only while its signer is a reader or an active admin now (`check_cred_wrap`, `may_wrap_cred`; vector `cred_org_removed_admin_is_no_wrapper`, KM-35).
  For `org` and `wg` scopes the log keeps a former holder's wraps valid (`log.epoch_holders`), but the epochs of `OCK` are no entries of the log, so there is no such rule for it.
  The admin who makes an epoch (`org-rotate`, or the first epoch of a transfer or a KAS login) signs every wrap of it; when that admin is removed or demoted, every reader's wrap of that epoch - the remaining admins' and the devices' - is refused, and records under it, subscriptions and the KAS login alike, open for nobody.
  The remaining admins then hold no key of the current epoch, at most an older one, and no catch-up helps (the stored wraps exist, signed by the former admin); the rotation cannot start (it must open every record first).
  `credentials show-kas`, `reveal-kas`, `set-kas`, `move-kas`, `subscriptions mailbox --from-kas` and `subscriptions org-rotate` answer `org_key_missing`: an epoch of a record or of the hub above every held one, after the wraps are read once more (`agent_platform.orgsubs`).
  `subscriptions org` lists such a subscription as `unverifiable` `org_key_missing`.
  Shown by `tests/platform/tool/test_org_kas.py::test_the_remaining_admins_lose_the_key_when_the_admin_who_made_its_epoch_leaves` (no epoch left) and `::test_a_remaining_admin_without_the_current_epoch_gets_org_key_missing_everywhere` (an older epoch left).
- There is no working path for the remaining admins with today's tools: they would have to delete every record of the organization and make a new epoch, which `org-rotate` refuses without a key of the current one.
  Until the owner decides, the safe order is: an admin who stays runs `agent-platform subscriptions org-rotate --org <org>` before the admin who made the current epoch is removed or demoted, so that the new epoch is made and wrapped by an admin who stays (a rotation by the admin who leaves would sign the new epoch with that admin's key again).
  The symptom of the wrong order is `org_key_missing` for every remaining admin; the tool's hint for it (`errors.NEXT_FOR_REASON`) and the web's text `credentials.orgkas.key-missing` name this case.
- Options for the decision: a rule for `cred` wraps like `epoch_holders` (accept the wrap of a former admin for an epoch it was a reader of, bounded like the rule of a former reader in ADR-418), or a recovery path that deletes the unreadable records and starts a new epoch; both change the key model (KM-35, the shared vectors) and are left to a change of their own.
