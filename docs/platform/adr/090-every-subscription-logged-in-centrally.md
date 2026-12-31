# ADR-090: Every subscription logged in centrally – several logins per owner, measured, used only where the owner switches it on

Status: Accepted (2026-11-25); amended by ADR-703 (2026-12-03): §3 - the hub's mirror of the use also decides which
other users see a subscription their sessions may use
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §2 and §4: login, renewal and measurement run in the central executor, not on a runner device of the platform; devices of an organization keep this decision until D-538-1 (§6).
Amended by [ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md) (2026-12-21): §3 - a use that names an organization also serves the private organizations of its active admins (private, the admin its only active user member), without the owner naming them, while the switch `admin_private_accesses` is on; the runner admits it from its verified logs.
Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) (2026-12-08, rule E-73): §3 - the hub chooses which subscription a session uses; the runner opens the ordered records and, only to check their sealed use while a gateway may hold their token, the records its live sessions are bound to or hold - no other listed record -, and uses a record only after checking its sealed use.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-08, rule E-76): §4 - the hub names the measuring device; the devices no longer elect one among themselves.
Amended by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (2026-12-27, section "Amendment of 2026-12-27: both programs alike for a person"): §1 and §3 hold for `openai_subscription` records as well.
Amended by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (2026-12-27, section "Amendment of 2026-12-27: one login for both programs"): §2 holds for them and `program.login` as well.
Amended by [ADR-538](538-a-runner-is-only-hardware.md) section 5a (2026-12-27, pull request #3401): §3 and §5 - the pool consists of shared subscriptions only; the token files ended and are no subscriptions any more.
Amended by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (2026-12-28, section "Built: every subscription of a person takes a use (2026-12-28)"): §1 - the owner chooses the use of the primary record like that of every other one, and the record loses its mark with that choice.
Amended by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (2026-12-28, section "Built: the own sessions as a use (2026-12-28)"): §1 and §3 - a use that names the owner itself serves the owner's own sessions, for any number of records.
Amended by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (2026-12-29, section "The primary record of the first program is one like the second's (2026-12-29)"): §1 - the primary record has a name, a note and an own mailbox like every other one, and the clients open every body of its contract.

- [KONZEPT](../KONZEPT.md): [E-30](../KONZEPT.md#e-30), [E-31](../KONZEPT.md#e-31), [E-07](../KONZEPT.md#e-07), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: Every subscription, Claude or ChatGPT, logged in centrally: several subscription records per user and provider (primary = own sessions), login and renewal by the platform device, measurement per record, use per subscription (default measure only; organizations or the operator pool, trusted from the sealed body only), which replaced the token files

## Context
- Rule [E-31](../KONZEPT.md#e-31): every Claude subscription of a user is logged in on the platform, nothing runs on a
  computer of the user.
  [E-30](../KONZEPT.md#e-30) (KOR-68) shows the remaining quota of all of a user's subscriptions;
  [E-07](../KONZEPT.md#e-07) lets approved organizations use the operator's subscriptions; [E-04](../KONZEPT.md#e-04)
  and [E-27](../KONZEPT.md#e-27) require every step without a browser; [E-25](../KONZEPT.md#e-25) forbids new
  protection layers nobody ordered.
  Accesses of a person are never shared without that person's explicit switch.
- Built before: one `claude_subscription` record per user (`hub.credential`, unique per owner and kind except
  `github`), stored by a device answering `claude.login` (setup-token relay or mailbox automation,
  [ADR-011](011-claude-subscription-login.md), 05-runner §11) or by the user's agent tool
  ([ADR-056](056-delegated-agent-access.md)); it serves the owner's own sessions and its quota is polled by one
  elected device (05-runner §10.6).
  The operator's subscriptions were token files that a process on the operator's
  computer renewed and copied to the platform device ([ADR-052](052-operator-subscriptions.md), ended on 2026-12-27); the organizations
  that may use them are root-signed in the platform log ([ADR-079](079-no-approval-as-precondition.md)).
- The pattern for several records of one kind exists: GitHub identities ([ADR-078](078-github-identities.md) §1).

## Decision

### 1. A subscription is a `claude_subscription` record (stage a)
- A **subscription** is one `claude_subscription` credential record of a user, named by its record ID.
  A user may
  hold up to `MAX_SUBSCRIPTIONS` (200 since 2026-12-04 at the operator's request; 40 before, the size of the reported
  list of KOR-68) of them, the primary one included; the owner is always a user (no
  company subscriptions).
  The hub sees what it sees of every record (ID, owner, kind, version, epoch, times) plus the
  primary mark – never a token, an address, a name or a note.
- **The primary record stays as it is.**
  Every user's existing record is primary (migration), the endpoints from
  before (`/v1/me/credentials/claude_subscription`, `/v1/device/credentials/{owner}/claude_subscription`, the
  rotation, the web client, the agent tool's `claude connect` and `claude login`) address it only, and its body keeps
  the old form (`token`, `email`, `kind`, `expires_at`), because the deployed web client opens it, refuses any other
  form and would then block a rotation of the user's `CK` (until 2026-12-29; since then every form of its contract).
  It serves the owner's **own sessions** exactly as before
  (05-runner §10.1) until its owner chooses a use for it, which ends its mark (amended on 2026-12-28); it has no name or note (the overview shows it as "own sessions"
  with its address).
- **Further subscriptions** are created **without** the mark (`PUT /v1/subscriptions/{id}` by the owner, or a device
  answering `claude.login` with `subscription_id`) and never become primary: there is no endpoint that gives a
  record the mark (a hub-held mark could otherwise let the hub make a subscription serve sessions its owner did not choose).
  They serve
  no session until the owner switches them on (§3): the default is "measure only".
  The new endpoints refuse the
  primary record for writes without a `use` (`forbidden`: it is written through the endpoints from before); reading and deleting it
  there is allowed.
- **Body** of a further subscription (`contracts/credentials/claude_subscription.json`, additive): `name` (≤ 64
  characters, the owner's label), `note` (≤ 500, what it is for) and `use` (§3).
  `token` becomes optional: a record
  without a token is a subscription that is **not logged in** (after "log out", or before its first login); it
  serves nothing and is not measured.
  Name, note, address and use are sealed like the token: only the owner and the
  owner's eligible devices read them (E2E like every credential).
- **Rotation** of the owner's `CK`: as for GitHub (ADR-078 §1) the rotation must contain the primary records, and
  further subscriptions may be left out (the deployed web client does not know them).
  They keep their epoch until
  they are re-sealed: the device that measures the owner (§4) re-seals every further subscription under an older
  epoch than the newest one it holds (version + 1, author the device, `PUT /v1/device/subscriptions/{id}` without a
  request: allowed only for a non-primary subscription whose stored epoch is older than the owner's current one, the
  new version under the current epoch); the owner's clients may do the same.

### 2. Login on the platform device, renewal by the device (stage a)
- `claude.login` (05-runner §11.2/§11.3) takes optional `subscription_id` (the further subscription to fill; a new
  UUIDv7 chosen by the client creates it), `name` and `note` (taken for a new record; for an existing one only when
  given) and, for `automatic`, optional `email` (the address to sign in with when it is not the mailbox's own
  address, e.g. an alias delivered into it).
  With `subscription_id` the device reads the current record (if any),
  keeps its name, note and use, puts the new token and address and stores it with `PUT /v1/device/subscriptions/{id}`
  while answering the request; without it everything is as before (the primary record).
  A runner that understands
  the new fields announces the feature `subscriptions` (ADR-060 decision 6) - as long as its login program is found
  (2026-12-08: while it is missing the runner announces `login.cli_missing` instead, so it takes no login; 05-runner.md
  section 11.2); clients send them only to a device that announced it (`GET /v1/me/devices` lists the features), so
  an older runner never gets a body it refuses.
- The authorization happens in the owner's own browser (link and code as today) or by the mailbox automation; the
  token is created on the device and never sent to a computer of the user.
- A setup token lives a year and has no refresh token; "renewal by the device" is therefore the device's own new
  login (the relay or the automation, started by the owner or the owner's agent with one command), never a copy from
  elsewhere.
  A token the usage endpoint refuses shows as "not readable" (§4); a token the model endpoint refuses
  blocks the pool entry (§3) – both lead to "log in again".
- **Log out** and the changes of name, note and use are written by the owner's client (browser or agent tool) as a
  new version of the record (author the owner or the owner's own-identity agent): it opens the record in memory,
  keeps the token (or drops it for "log out") and seals it again; nothing of it is stored or shown on the user's
  computer, as for every credential today.
  The provider offers no revocation of a setup token that the platform could
  call; the result names where the owner revokes it at the provider.
  **Remove** deletes the record's live row (since rule [E-66](../KONZEPT.md#e-66) its metadata stays in
  `hub.row_history`, never the sealed token).

### 3. Use per subscription, default "measure only" (stage b)
- `use {pool: bool, orgs: [org_id]}` in the sealed body says which sessions besides the own ones (primary mark) may
  use the subscription: `orgs` names organizations explicitly (≤ 50); `pool: true` puts it into the operator's pool
  for the organizations the root-signed platform log grants the operator's subscriptions (ADR-079) and counts only
  when the owner holds the platform role `operator` in the verified platform log (for anybody else the root's list is
  not the owner's switch).
  Missing or empty `use` = measure only.
  A user never gets someone else's subscription unless
  its owner switched it on for that very organization (or, as the operator, for the pool).
- **The runner trusts only the sealed body.**
  The hub keeps a plaintext mirror (`hub.subscription_use`: record,
  organization, pool) that the owner's client sends with the record write (`PUT /v1/subscriptions/{id}` `use`), only
  to know which devices to tell (amended by [ADR-703](703-subscriptions-my-tasks-may-use.md) §1: also which other
  users see the subscription, with its measured use and never its owner, because their sessions may use it; amended by
  [ADR-754](754-the-owner-of-an-organizations-shared-subscription.md): one shared with an organization names its owner
  by ID to the members of that organization).
  A device that re-seals or logs in a record keeps its `use` (an eligible device can
  read the token anyway; trusting its `use` adds nothing).
  The desired state of a device lists `shared_subscriptions: [{subscription_id,
  owner_id}]` for the organizations it serves (amended by
  [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md): by the one rule of the list, with `orgs`, the
  organizations each is released for); the runner fetches each record by ID (`GET
  /v1/device/subscriptions/{id}`, eligible for the owner's `CK`), verifies it as every record and uses it for a
  session of organization O only when the sealed `use` allows O (and, ADR-788, the row names O).
  A hub can hide a
  subscription, never widen its use.
  A device that cannot open the owner's `CK` cannot use the subscription (it is skipped).
  (Amended by
  [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §5, 2026-12-08: the runner no longer fetches and
  opens every listed record; it opens the records the hub's access orders name and, only to check their sealed use
  while a gateway may hold their token, the records its live sessions are bound to or hold as their installed
  holder - no other listed record -, makes
  the same checks and reports a refusal instead of taking another record.)
- **Selection** (05-runner §10.1): the shared subscriptions are the operator pool.
  Until 2026-12-27 the token files of ADR-052 were a second source of it.
  `auto`: own subscription (primary) → own API key → **pool** (shared subscriptions whose `use` allows the session's organization - amended by
  [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md): whose row's `orgs` names it and whose sealed
  `use` allows it; the pool's shared subscriptions only for an organization the platform log grants) → `platform`.
  Within the pool the
  rules of ADR-052 and ADR-081 apply unchanged (most room, fewest bound sessions, binding to the source not the value,
  blocks on `401`/`403` until the source changes – a new login is a new record version –, exhaustion, cost class
  `dfx`, reported as `claude_subscription`).
  Pool entries of records are named `sub-<record ID>` in bindings, limits
  and logs; the readings are per record (§4), and no item reports the pool as a whole.
  (Amended
  by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §2 to §4 and §6, 2026-12-08: the hub walks this
  order and chooses within the pool, and it keeps the blocks and the exhaustion; since the amendment of 2026-12-31
  the highest product of the 5-hour and the week share wins after its division among the starts in flight.)
  (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6, 2026-12-14: the block of a record also ends when its current version is shown to work after the block - a readable reading or an answered request -, unless it is confirmed by an earlier end of a block of the same version within 24 hours and a session placed since that end, which only a new version ends.)
  (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6, 2026-12-14: a `401`/`403` of a record blocks only the record version the session's gateway held, and a refusal of a version a later write replaced blocks nothing.)
- A use switched off (new version without the organization) withdraws the subscription at the next renewal: a bound
  session moves to another usable pool entry in place, or waits/fails as for an exhausted pool (ADR-081).
  (Amended by
  [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md) §4: the same for every end of a release; without
  another entry the access is withdrawn at once and the session is paused or fails - it never keeps the token.)

### 4. Measurement and overview (stage a)
- The elected device of an owner (`quota_poll_owners`, now every owner with any subscription record; since ADR-538
  step P2 elected among the central executors that take the measurement only, for every owner one of them is eligible
  for) polls, besides
  the primary record as before, every further subscription that holds a token, every 900 s with the rules of 05-runner §10.6, and sends `quota {owner_id,
  subscription_id, …}` (additive; only to a hub whose device state carries `subscriptions.api >= 1`).
  The hub keeps
  the newest reading per record (`hub.subscription_quota`, dropped with the record) and serves
  `GET /v1/me/subscriptions`: per record the metadata, the primary mark, the measuring device, the last reading
  (windows and `fetched_at`) or `unreadable` with its time; the use is read from the sealed record by the client.
  "Not logged in" is known to the owner's client only (the token is sealed); the client shows it with "log in now".
  The usage endpoint may refuse setup tokens (05-runner §10.6); such a subscription shows "not readable" with the
  time of the refusal instead of windows – the readings are as good as the provider allows.
- The agent tool (E-04, E-27): `agent-platform subscriptions list` (every subscription with label, address, status
  – logged in, not logged in, not readable –, use, last reading and measuring device), `add --name [--note]
  [--automatic [--email]]` (creates the record through the login and answers the authorization link as `next`),
  `login --id` (log in again), `rename`, `note`, `use --id (--measure | [--pool] [--org …])`, `logout --id`,
  `remove --id`; each in the lookup (`words`, `example`, KOR-67) and in `agent-parity.md`.
- The KOR-68 overview shows these readings beside the reported ones; equal `key` = the record ID.

#### 5. Moving off the token files (stage b)
Since 2026-12-27 a token file is no subscription and no device reads one ([ADR-538](538-a-runner-is-only-hardware.md) section 5a).
What is left to do per account and device is in [operator-subscriptions.md](../runbooks/operator-subscriptions.md) section 4: log in with `use.pool`, switch off the process that renews and copies the files, remove the settings, delete the files.
Until then the files stayed readable while `OPERATOR_SUBSCRIPTION_DIR` was configured, and the operator deleted an account's file after its central login, so that no account sat in the pool twice.

## Consequences
- The hub additionally sees how many subscriptions a user holds, which is primary, the time and device of each
  reading and, for shared ones, which organizations may use them (04-crypto §7).
  A hub that drops a mirror row only
  hides a subscription; it cannot let any organization use a subscription its owner did not switch on.
  Like every
  record, a hub can withhold a newer version from a device that never saw it (the device then still acts on the older
  `use`); a device that saw a version never goes back (no rollback).
  A record removed and stored again under its ID begins at version 1 again: the device takes it at a lower version only when its author signed it later than the one the device holds (05-runner §10.6).
  Bounding this further would be a new protection
  layer (E-25).
- A shared subscription is usable on the devices that hold its owner's `CK` – in practice the platform device that
  logged it in.
  That a subscription is shared with an organization is the owner's decision and responsibility (terms
  of use, as ADR-052).
- Roll-out: hub first (it accepts the old items and requests), then runners (they announce nothing new; they send the
  new item form only to a hub that announces it), then the agent tool; the web view follows KOR-68.

## Alternatives considered
- A use list at the hub only: a hub could hand any subscription to any organization (zero-knowledge hub, ADR-003).
- Sharing by copying the token into a record of each organization: copies of a personal access; a new login would
  have to be copied again.
- Keeping the file sync and only adding names: the token would still be renewed on the operator's computer (E-31).

## Deviation from DESIGN.md
None beyond [ADR-052](052-operator-subscriptions.md) (superseded on 2026-12-27 by [ADR-538](538-a-runner-is-only-hardware.md) section 5a).
