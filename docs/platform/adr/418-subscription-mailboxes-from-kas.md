# ADR-418: Subscriptions take their own mailbox over from the KAS account of the mail provider

Status: Accepted (2026-12-02; operator's request of the same day)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): the `kas` record is opened, and the mailbox it sets is checked, only by the central executor; runner devices of the platform cache no credential record from P6 (§2, §6); devices of an organization keep this decision until D-538-1 (§6).
Amended 2026-12-23 by the owner's decision on the KAS login (section "Amendment of 2026-12-23" below, with [ADR-1892](1892-subscriptions-owned-by-an-organization.md)): the `kas` record belongs to the organization; a user's record stays only until it is moved.
Amended 2026-12-27 by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (section "Built: one list and one shape"): with `list=one` the organization's list names the KAS login in its own field `kas`, null for an agent paired to a session; where this record says `program_records`, that is the form for older clients.
Amended a second time on 2026-12-27 by ADR-1882 (section "Amendment of 2026-12-27: one login for both programs"): `subscriptions mailbox --from-kas` takes the subscriptions of both providers.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): the sections "The password and the reveal" and "Never to a session" are superseded where they bar the agent with full access of an admin, the hosted orchestrator included; a session without full access stays barred.
[ADR-5437](5437-the-mail-provider-login-for-the-agent-with-full-access.md) opens both: the agent with full access shows the password on the proof of its own key, and the hosted orchestrator uses the login like the agent a person connected.
Where this record says that only the person's own identity shows the password or runs `--from-kas`, or that the login never reaches a session, it holds for the agent of an ordinary session alone.
Amended on 2027-01-02 by [ADR-5505](5505-taking-mailboxes-over-from-inside-a-session.md): inside a session `subscriptions mailbox --from-kas` has a device make the calls of the mail provider as the sealed device request `kas.call`, for the hosted orchestrator with full access and never for the agent of an ordinary session.
Where this record says that no device request uses the login or that no device reads it, it holds for the stored record, which the hub serves to no device; the sender of a `kas.call` opens the record and seals the login for the one call to a device that holds the owner's credential key, which keeps it in memory for that call alone.

- [KONZEPT](../KONZEPT.md): [E-04](../KONZEPT.md#e-04), [E-31](../KONZEPT.md#e-31), [E-33](../KONZEPT.md#e-33)
- Deviates from DESIGN.md: no
- Summary: The agent tool's `subscriptions mailbox --from-kas` (only the user's own identity) gives further Claude subscriptions without an own mailbox the mailbox of their address:
  it reads the mail accounts of the user's KAS account at the mail provider through the provider's public SOAP API (`KasAuth`, `KasApi`), matches each subscription's address exactly, sets a new random password on the matched mail account (`update_mailaccount`, nothing else changes), stores the own mailbox in the sealed subscription record and lets a device check it;
  `--dry-run` lists the plan only.
  The KAS login is a credential record of the new kind `kas` (`credentials set-kas`)

Builds on [ADR-100](100-parallel-subscription-logins.md) §1 (an own mailbox per subscription, `subscriptions mailbox`,
`mailbox.check`) and [ADR-090](090-every-subscription-logged-in-centrally.md) (further subscriptions as sealed records).

## Context

- A further subscription renews an expired login by itself (`subscriptions login --automatic`) only through its own
  mailbox (ADR-100 §1): the sign-in mail goes to the subscription's address, and only that mailbox receives it.
- The organization's Claude accounts all use addresses of one mail domain whose mailboxes live in one KAS account of the
  mail provider.
  On 2026-12-02 two of thirteen subscriptions had their own mailbox; for the others an expired login
  could not be renewed without a person.
- The provider never shows an existing mailbox password; the only way to obtain one is to set a new one.
  Doing that by
  hand per account, and typing the password into `subscriptions mailbox --mailbox-password-stdin`, is slow and
  error-prone.
- The provider offers a public SOAP API for a KAS account: `KasAuth` (a session token for the login and its password)
  and `KasApi` with the actions `get_mailaccounts` and `update_mailaccount`; every answer names `KasFloodDelay`, the
  seconds to wait before the next call of the login, and a call too early is refused with `flood_protection`.

## Decision

### 1. The KAS login is a credential record of its own kind

- New credential kind `kas` with the body `{login, password}` (`contracts/credentials/kas.json`), sealed under the
  user's `CK` like every credential (04-crypto.md §4.4); one record per user (hub migration 0061 lets the change notices
  name the kind).
  `credentials set-kas --login <login>` stores it, the password only from stdin; `credentials list` shows
  the login, never the password; `credentials delete --kind kas` removes it.
  The web client knows the kind (its list,
  the `CK` rotation and the delete need the body check) and shows the login only.
- Only the agent tool uses it.
  Devices that hold the user's `CK` cache it like every record of the user; no device
  request and no session uses it.

### 2. `subscriptions mailbox --from-kas`

- The user's own identity runs it, and the user's agent with full access (ADR-5437): it replaces passwords at the provider.
- Targets: `--id <subscription_id>` or `--all-missing` (every further subscription); a candidate is a further
  subscription that opens, has an address to sign in with and no own mailbox.
  Every other one is `unchanged` with its
  reason (`primary`, `unverifiable`, `no_email`, `mailbox_present`).
  A subscription opens by the rule of `subscriptions list` (ADR-1892); one this version of the tool shows but cannot write, because a later version added a field, is `unchanged` `shown_only`: its new password could not be stored.
- `get_mailaccounts` once; a candidate's address is compared with every address of every mail account, exactly and
  ignoring case.
  No match is `unchanged` `no_match`, two mail accounts with the address are `unchanged` `ambiguous`.
- A mail account that already carries the address of a stored own mailbox (of another subscription, or a mailbox
  record of `mailbox list`) is `unchanged` `in_use`: its new password would lock that mailbox out.
  A mail account that
  two of the named subscriptions match is `unchanged` `shared` for both: setting its password twice would leave the
  first subscription with a mailbox that no longer opens while its result said `set_checked`.
  One of them can be named
  with `--id`; the others then see the mail account `in_use`.
  When a subscription or mailbox record of the user does not
  open on this computer, its mailbox is unknown and no mail account is known to be free: every match is `unchanged`
  `records_unverifiable`, and the answer names those records (`unverifiable`) to repair or remove first.
  A mail account
  whose `webmail_autologin` the list does not name (`Y` or `N`) is `unchanged` `autologin_unknown`: a password set
  without that switch would set it to `Y`, a change of another setting.
- `--dry-run` ends here: each match is `planned` with the mail account's login and the IMAP host.
  Nothing is written.
- Otherwise a device that checks mailboxes (`subscriptions.parallel`) is chosen before anything changes (none:
  `no_device`, nothing changed).
  Then one subscription at a time: a new password of 30 random letters and digits
  (`secrets`), `update_mailaccount` with `mail_login`, `mail_new_password` and the mail account's own
  `webmail_autologin` as read (the provider resets that switch to `Y` when a call that sets a password leaves it out),
  nothing else; the own mailbox stored through `subscriptions.change` (IMAP host `<KAS login>.kasserver.com`, the host
  the provider names for its mail accounts, port 993, the mail account's login as IMAP user, the subscription's
  address); then `mailbox.check` on that device.
  A call succeeded when its `Response` names `ReturnString` `TRUE`
  (a write such as `update_mailaccount` answers no `ReturnInfo`).
- Each result is `set_checked`, or `failed` with its reason: `kas_<code>` with `password_replaced` false (the
  provider answered with one of its documented faults: it refused the password, nothing changed) or `"unknown"`
  (`kas_unreachable`, `kas_response_invalid`, `kas_fault`: the call was sent but its answer did not arrive, did not
  read or was a fault this tool does not know, so the provider may have replaced the password; running the command
  again for the subscription sets a known one), `store_failed` (the password was replaced but not stored:
  `password_replaced` true; running the command again for the subscription sets a new one), `check_failed` or
  `check_unfinished`.
  A failure never stops the next subscription.
  Any `failed` ends the command with `kas_incomplete`
  (exit code 1) and the full list; a refused KAS login is `kas_refused` with the provider's code before anything
  changed.
- The flood delay: every call waits the `KasFloodDelay` of the call before (at most 60 s); `flood_protection` (of
  `KasApi`, or of `KasAuth` while a call opens its session) waits 2 s and asks again, at most twice; an expired session
  (`kas_session_invalid`) is opened again once.
- Order of the writes: the provider first, then the record.
  A failure between them leaves a mail account whose new
  password nobody knows, but the subscription still has no own mailbox, so the next run sets a new one; the other
  order could leave a record with a password the provider never accepted.

### 3. What it never does

- It never sends anything about a mail account that matches no subscription back to the provider.
- It never changes forwarding, quota, responder, aliases, the active switch or any other setting of a mail account.
- It never prints, logs or sends anywhere else the KAS password, the session token or a new mailbox password; the new
  password exists in memory between the provider's answer and the sealed record only.
- As amended on 2026-12-23: it never replaces the password of a mail account of the organization's KAS login while
  another run holds that login: two admins' runs never take one subscription over one after the other (the
  reservation of the amendment's `--from-kas` section), so the stored mailbox password is always the provider's.

### 4. Tests

- The KAS API is mocked completely (`tests/platform/tool/fakes/kas.py`): the session, the flood delay and
  `flood_protection`, an expired session, every fault the client knows and answers it cannot read, the list, a
  refused password, no match, two matches, several subscriptions and the dry run; the hub double stores the records;
  the device check answers valid, refused, failed, nothing, or cannot be sent; no test reaches the provider.
  The tests
  assert that no secret reaches the output, stderr, a log or the hub.

## Consequences

- A subscription whose address is a mail account of the KAS account gets its own mailbox in one command, and an expired
  login of it is renewed without a person.
- Whoever still uses the old password of a matched mailbox (a mail program, a person) is locked out: the guide and the
  command's help say so, and `--dry-run` shows the plan first.
- A KAS account with two-factor sign-in is not supported: the provider refuses the login (`kas_refused`).
- One more credential kind: hub, runner, web and the tool learn it together (contracts change KAS-01).
  A hub from before
  refuses `credentials set-kas` (`header_invalid`), so nothing is stored before the hub knows the kind.
  An agent tool
  from before leaves a `kas` record out of `credentials list`; a web client from before shows its credentials list as
  unavailable while a `kas` record exists, until it is reloaded from the updated hub that serves it.

## Amendment of 2026-12-23: the KAS login belongs to the organization

The owner decided on 2026-12-23: an active admin of an organization has access to everything of that organization, the KAS login of the mail provider included, without a grant per person; the KAS login is a login of the company, not of a person, so an organization is the only owner of a `kas` record.
This answers the open question of ADR-1892 with yes.
Everything below is behind the switch `org_kas` (`src/agent_hub/features.json`, contracts change ORG-KAS); while it is off, sections 1 and 2 hold as written.
The organization's KAS login is on exactly while both switches `org_kas` and `org_subscriptions` are on (`org_subscriptions` gives the admins the organization's key, without which no admin opens the record).
The hub (`routes.org_kas_on`), the agent tool (`orgkas.org_kas_on`, from the one read of `GET /v1/config`) and the web (`orgKasOn`) apply this one rule.
With either switch off everything behaves as with `org_kas` off: the user stores the own `kas` record as before, the organization's routes answer `404` and its commands answer `org_kas_off`.
"The switch" below means both.
One exception holds whatever the switch says ("The key the remaining admins need" below): when an epoch of the organization's key lies above every epoch the admin holds, `subscriptions org-rotate` answers `org_key_missing` instead of `epoch_stale`, `author_not_writer` or `version_conflict`.
In that case `subscriptions org`, `subscriptions login`, `mailbox`, `rename`, `note`, `logout` and `use` with `--id` and `subscriptions transfer --back` name such a subscription `org_key_missing` instead of `epoch_stale` or `author_not_writer` (`agent_platform.orgsubs`); every other answer is as before, and the web's views of the organization's subscriptions are unchanged.
Two more differences of the tool's existing answers hold with the switch off (contracts change ORG-KAS, "Agent tool"): the `next` of `not_in_session` names the new commands (`relay.ORG_KAS_IN_SESSION`).
And `credentials set-kas` and `subscriptions mailbox --from-kas` read the switch (`GET /v1/config`) after their own checks of the arguments, so a failure of that read is answered where before the next call to the hub failed.
`set-kas` checks its login and password first: for an invalid one it sends no switch or credential request, as before, while the account preparation of every writing command runs as before.
`credentials list` keeps its answer when that read fails, and with the switch on also when its one read of `GET /v1/me` fails, and `subscriptions mailbox --org` without `--from-kas` is `kas_org_option` where the parser refused the unknown option before.
No new ADR is needed: the decision changes the owner of the record of this ADR within the key and rights model of ADR-1892, as ADR-1882 amended ADR-1892 for the second program's subscription.

### The record

- An organization owns at most one `kas` record, its primary record of the kind (migration `20261224120548_org_kas` widens `credential_org_check`; the unique index `credential_owner_primary` keeps it to one).
  More than one KAS account per organization is not supported.
- It is sealed under the organization's credential key `OCK` (ADR-1892 section 2): its readers are the active admins and their agents that are not revoked (and the organization's devices that hold `OCK`, which never open it: the device routes serve an organization only its records of `records.ORG_PRIMARY_KINDS`, so no device reads it and no change of it is noticed to a device).
  It shares the readers of `OCK`, the right `org:admin` and the `404` rule of ADR-1892: a member that is no admin, a former admin and an admin of another organization get `404 not_found`.
  The hub keeps no stored verdict for it (`agent_hub.subscriptions.verdict` judges the two subscription kinds only): a verdict places sessions on subscriptions, and no session uses the `kas` record; its author is verified by the clients, the tool and the web, with the rule of a former reader below.
- Every active admin stores, replaces, reads and removes it: `PUT`, `GET` and `DELETE /v1/orgs/{org}/kas` (`agent_hub.credentials.orgkas`), audited `credential.put` and `credential.delete` with `owner_kind` `org`.
  Its body is the one of section 1 (`contracts/credentials/kas.json`) with one optional field, `takeover`, the reservation of a running `--from-kas` (below); it is no secret and never shown with the password.
- A delete names the record the admin's client showed: `DELETE /v1/orgs/{org}/kas?record_id=…&version=…`, compared with the stored record under the organization's lock.
  Another record or version - stored, replaced or deleted and stored anew by another admin meanwhile - is `409 version_conflict` with the stored version, nothing deleted or audited, so an admin who confirmed deleting version n never deletes one stored after it.
  The tool and the web refuse to delete a record that holds a live reservation of a running `--from-kas` (`kas_takeover_running` with `until`) before they send it; the hub never reads the sealed body, so a record that does not open on the client is deleted by the ID and version its header names.
- The rotation of `OCK` (`subscriptions org-rotate`) seals it again with every other record of the organization, all or nothing; `GET /v1/orgs/{org}/subscriptions` lists it among `program_records` for it.
- A user stores no new `kas` record any more: `PUT /v1/me/credentials/kas` is `403 forbidden` with reason `org_owned`.
  A user's record from before is never deleted or lost silently: it stays readable and deletable for its owner and is sealed again by every rotation of the owner's `CK`, and `credentials list` names it with the command that moves it.
- **The move** (`POST /v1/orgs/{org}/kas/move`, `agent-platform credentials move-kas`): the owner's client opens its own record with `CK` and seals the same body under `OCK` with the same ID and the next version; the hub changes the owner of the same row in one statement, so the user's record disappears exactly when the organization's is stored.
  While the organization holds a record already nothing changes (`409 conflict`, reason `exists`).

### The author of the organization's record: a former reader

- A client opens a record of the organization only when its author is a reader of `OCK` (ADR-1892 section 2).
  For the `kas` record alone the client accepts, besides a reader of the verified log's current state, a **former admin**: a principal that was an admin of the organization, or an agent of such an admin, in some earlier state of the organization's verified membership log, unless it is an agent revoked by the current state.
  Never a device: no device writes this record, so a device is no author of it at all - neither one assigned now (a current reader of `OCK`) nor one that was a reader.
  Its signature is checked with the signing key it had in the newest such state (`agent_platform.orgsubs.former_reader_key`).
  A key of this path is valid **only for a record under the newest epoch of `OCK` the reading client holds** (`max` of its epochs); a record under an older epoch is `author_not_writer`.
  `opened_org_record` applies the rule with `former` for the kind `kas` only: in `credentials show-kas`, `reveal-kas`, `--from-kas` and the rotation's own read in `subscriptions org-rotate`; the web client mirrors it (`orgKasAuthorKey` in `web/src/core/credentials/orgkeys.ts`, applied by `openOrgKas`; every other record keeps `orgAuthorKey`).
- Why: when the admin who stored the KAS login is removed or demoted, its record would otherwise not open any more, and `org-rotate`, which is all or nothing, would be blocked for the whole organization exactly when the rotation must run.
  The rotation then seals the record again, signed by the rotating admin under the new epoch.
  This holds only while the remaining admins hold the current epoch of `OCK`, that is while the admin who made that epoch stays an admin: the rule of a former author concerns the record's signature, not the wraps of the key (below, "The key the remaining admins need").
- Why this suffices: a rotation seals every record of the organization again, signed by the rotating admin, but it is not the only write that makes a new epoch of `OCK`: a company GitHub record is stored with an epoch of its own (`PUT /v1/github-identities/{id}` with `key`, ADR-078 section 1), which seals no other record again.
  So the hub refuses such a write while the organization's `kas` record has an author that is no reader of `OCK` any more by the hub's own rule (`org_cred_readers` with the admins: an admin or an admin's agent that left).
  The answer is `409 conflict` with reason `org_rotate_first`, nothing stored (`agent_hub.credentials.records._new_org_epoch`; one probe of `credential_owner_primary` beside the reader set the route reads anyway).
  An admin who stays rotates first (`agent-platform subscriptions org-rotate --org <org>`), which seals the record again under that admin's name; then the company write goes on.
  The rotation itself is never refused for this, and without a `kas` record nothing changes.
  So a record of an author who left lies under the newest epoch until the next rotation.
- What the refusal does not cover: a company write while the record's author is still a reader, followed by that author leaving before any rotation, leaves the record under an epoch below the newest one, so it does not open and the rotation is blocked.
  The safe order of "The key the remaining admins need" below covers it: an admin who stays rotates before an admin is removed or demoted.
- What stays refused:
  - After a rotation, anything a former admin signs under an older epoch it still holds (admins keep the old epochs, and a hub could serve such a record): it is not under the newest epoch.
  - The former admin gets no wrap of an epoch made after it left (the rotation wraps only the current readers), so it cannot seal anything under the newest epoch after the rotation.
  - A principal that never was an admin or an admin's agent in any state of the log (a member, a stranger, any device) and a revoked agent (`author_not_writer`), and every other record kind of the organization, which keeps the rule of the current readers.
- The remaining window: before the rotation, a former admin still holds the current epoch and could sign a record under it, which a hub could serve (`rotation_due` marks the organization until an admin rotates; the hub itself stores no write of anybody who is no active admin).
  The same holds for a client that has not received the newest epoch yet (its catch-up still pending): for it the newest epoch it holds is an older one.
  The epochs of `OCK` are no entries of the membership log, so the log cannot bound the window more tightly.
- The hub keeps no stored verdict for the `kas` record (its verdict judges the two subscription kinds only, which sessions are placed on, and no session uses this record), so no route of the hub is blocked by such a record; the clients verify its author with the rule above.

### The password and the reveal

- An admin must be able to sign in to the provider's web panel, so reading includes the password.
- It is shown only on an explicit command or click of the person's own identity: `agent-platform credentials reveal-kas` (the person's agent with full access proves the act with its own key, ADR-5437; the agent of an ordinary session is refused, `human_only`) or the web's "Show password" (German "Passwort anzeigen"; "Hide password" hides it again), the hook `useReveal` of `web/src/ui/hooks/useReveal.ts`, which the vault's values share.
- The client opens the record itself and first reports the reveal to the hub (`POST /v1/orgs/{org}/kas/reveal` with the ID and version of the record it opened; another record or version than the stored one is `409 version_conflict`, nothing audited).
  The hub answers the `404` rule first (an unknown or malformed organization, anybody who is no active admin of it, also an agent of such a person).
  Then it admits only the person's own identity (`403 forbidden`, reason `human_only`, for an agent of an active admin with its own identity or one paired to a session) and writes the audit row `credential.reveal` without the value; the client shows the password only after that answered.
  The password never appears in a list, a log, an audit detail, an error or a test output.
- An admin's agent is technically a reader of `OCK` (ADR-1892 section 2) and can open the record; the rule is enforced where it can be: the hub's reveal route, the tool's refusal of an agent, the session's refusal of the command, and `subscriptions mailbox --from-kas`, which runs only as the person's own identity.

### Never to a session

- The owner's order of 2026-12-23: the KAS login never reaches a session - neither the hosted orchestrator's agent nor an agent of a platform session reads, stores, reveals, moves or removes it.
- The key cannot enforce this: an admin's agent is a reader of `OCK`, so it could open the record once it had it.
  The hub's routes enforce it, so such an agent never receives the sealed record (`agent_hub.credentials.orgkas.admit`, `agents.scope.session_paired`).
- Every route of `/v1/orgs/{org}/kas` answers an agent paired to a session, after the `404` rule, `403 forbidden` with reason `human_only`.
- `GET /v1/orgs/{org}/subscriptions` leaves the `kas` item out of `program_records` for such an agent.
- `POST /v1/orgs/{org}/credentials/rotate` is `403 forbidden` `human_only` for such an agent while the organization holds its `kas` record: the rotation must carry every record, all or nothing, and a session never holds this one; without a `kas` record its rotation is the one of before.
- Every active admin reads the record, so a new admin is the person's decision: an agent paired to a session makes one only with the person's step confirmation, whether the organization holds a `kas` record or not (ADR-1528 section 3).
  Whoever stores the login gives it to the admins the organization has, and to those who accept an admin's invitation that is still open: before storing it, an admin checks the open invitations and revokes the ones not wanted.
- The hub's list of routes refused to an agent paired to a session, `agents.scope.ORCHESTRATOR_EXCEPTIONS`, is not used for this, for three reasons.
  Its gate (`agent_hub.http.pipeline.check_auth`) refuses before the handler runs, so before the `404` rule of `rights.require`, while this order needs the `404` first and `403 human_only` after it.
  While `step_confirmation` is on, the person's step confirmation lifts that gate for the hosted orchestrator (`scope.steps_confirmable`, `pipeline.step_gated`), which would break "never to a session".
  And the list and the rotation are refused only while the `kas` record is there, which a gate keyed on method and path cannot express.
- The tool in a session refuses `credentials show-kas`, `reveal-kas`, `move-kas`, `delete-kas` and `subscriptions mailbox --from-kas` (`not_in_session`), `credentials set-kas` while the organization's KAS login is on, and `subscriptions org-rotate` of an organization that holds its KAS login (the hub's `human_only`, nothing changes); ADR-1750 gap G1 names them.
- While the organization's KAS login is off nothing new is stored, moved or shown, and `set-kas` stores the user's own record in a session as before.
  A `kas` record of the organization stored while the switch was on stays stored: it is listed in `program_records`, sealed again by every rotation and kept from sessions.
  The list and the rotation above hold whatever the switch says, so a session's rotation stays refused while the record is held; a company write of a new epoch is refused with `org_rotate_first` while its author left, and `subscriptions org` names the record while it is held.

### `subscriptions mailbox --from-kas`

- While the switch is on it takes the organization's KAS login only (`--org`, else the team organization the tool takes without it, "Private organizations" below), for every active admin alike, and the organization's subscriptions only, each opened with `OCK`; their mailboxes are stored and checked as the organization's.
- A further subscription of the user's own is no candidate then (`--id` of one is `kas_not_org`): the owner decided "the organization's login only", so it moves to the organization first (`subscriptions transfer`).
  Its mailbox still counts as `in_use`.
- Without the organization's KAS login the command is `invalid_argument` with reason `org_kas_login_missing` (its `next` names `credentials set-kas` and `credentials move-kas`); on the user's own path of before it stays `kas_missing`.
- `--org` belongs to `--from-kas`: without it `--org` is `invalid_argument` `kas_org_option`, and while the organization's KAS login is off `--org` is `hub_refused` `org_kas_off`.
- The other reasons of the tool for the KAS login: `kas_org_missing` (no team organization), `kas_org_unconfirmed` (none the user joined itself; name one with `--org`) and `kas_org_ambiguous` (several team organizations and an admin of several of them or of none; name one with `--org`), `org_kas_missing` (no record, or no active admin), `org_kas_exists` (a move while the organization holds one).
  Also `kas_unverifiable` (the own record does not open on this computer, so it is not moved), `kas_resign_first` (a replaced agent of the user wrote the own record: `credentials rotate --force` signs it again first, then the move; `credentials list` names both in this order), `org_owned` (the hub refuses an own record while the organization's KAS login is on).
  `kas_not_admin`: only an admin moves a login to the organization, so `move-kas` of a user who is none is refused before the own record is read, and that user's row of `credentials list` names an admin's `set-kas` and then the delete of the own record (after `credentials rotate --force` for a record a replaced agent wrote).
  In a run of `--from-kas` a write refused for a changed owner or a mailbox set meanwhile is `store_failed` with the error `hub_refused` (`owner_changed`, `mailbox_present`).
- Every safety rule of section 2 stays: the dry run, the exact match, `in_use`, `shared`, `records_unverifiable`, `autologin_unknown`, the flood delay, the order of the writes and the person's own identity.
- Against a concurrent transfer (`subscriptions transfer`, either direction) and a concurrent login: right before the provider's password changes, the subscription is read once more.
  It must still be the organization's, have no own mailbox and name the address its mail account was matched by, ignoring case (a login may replace the address; else `unchanged` `candidate_changed`, nothing sent).
  The own mailbox is then written only to a record of the organization that still names that address, in every attempt of the write (`subscriptions.change` with the owner pinned).
  A record that changed owner, got a mailbox or names another address in between is `failed` `store_failed` with `password_replaced` true and `error_reason` `owner_changed`, `mailbox_present` or `address_changed`, and nothing is written into it.
  A second read the hub refuses or does not answer is `failed` `reread_failed` for that subscription alone, with the error's code and `password_replaced` false - nothing was sent for it - and the next subscription goes on, as section 2 requires of every failure; the answer lists every subscription.
  These checks belong to the organization's path only: while the organization's KAS login is off the takeover of the user's own subscriptions is the one of before, without the second read, without a pinned owner and without a comparison of the address (a login that replaces the address of an own subscription meanwhile is not seen there, as before).
- Against a second admin's run at the same time: both runs could pass the second read before either stores, and the later one would replace the provider's password after the first one stored it, so the stored password would be wrong.
  So a run reserves the organization's KAS login for itself and holds it through every subscription's provider write, store and check (`agent_platform.kas_mailbox.Reservation`).
  It takes the reservation right after it chose its device (`no_device` before anything changed) and before it reads the subscriptions, the mailboxes in use and the mail accounts: the whole plan is made under the reservation, so a run that waited for another one sees the mailboxes that one stored (`in_use`) and never replaces a password the other one just stored.
  The reservation is the optional field `takeover` `{by, run, until}` of the organization's `kas` record, written with the record's versioned `PUT` (`expected_version`): of two runs exactly one stores it, the other reads it again.
  A live reservation of another run refuses the command before anything is sent to the provider: `hub_refused` with reason `kas_takeover_running` and `until`, nothing changed.
  It lasts thirty minutes, longer than one subscription can take (one call of the provider with its flood delay of at most a minute and its retries, the store and a check of at most 600 s, about twelve minutes); one whose `until` passed (a run that crashed) is taken over by the next run.
  Before every subscription the run reads the record again - one read of the hub, no call of the provider - and requires its own reservation; it extends it once less than twenty-five minutes are left.
  Only the first write creates a reservation; the later ones only extend the run's own.
  A record without this run's reservation - deleted, stored anew without it (by a store after a deletion, or a move), or taken over by another run after it ran out and maybe released already - means the reservation is lost: the run takes no further subscription over and reports every one left `failed` `takeover_lost`, `password_replaced` false, nothing sent for it.
  A read or renewal that fails itself (the hub refuses or does not answer, the record does not open) leaves the run unable to tell whether it still holds the reservation, so it stops the same way:
  every subscription left is `failed` `reservation_check_failed` with the error's code (`error`, `hub_error`, `error_reason`) and `password_replaced` false, nothing sent for it, while the subscriptions before keep their results, a `store_failed` with `password_replaced` true included; the run ends with the complete `kas_incomplete` report, as section 2 requires of every failure.
  The run works at the provider with the login of exactly the body its reservation was written into, also after that write was read again: a login another admin replaced, or deleted and stored anew, between the run's first read and its reservation is the one it reserves and the one it uses, never the one it read first.
  It is released at the end of the run, also after a refusal or a failure; a release that fails ends at `until`.
  An assumption: the computers compare an `until` that another computer's clock wrote with their own clock (the tool's `orgkas.live`, the web's store and delete).
  The margin between the renewal at twenty-five minutes and the longest subscription, more than ten minutes, is the difference between the clocks of two admins' computers it tolerates; computers whose clocks differ by more could take a live reservation for one that ran out.
  The hub's own time is not used, because the hub never reads the sealed body and answers no time of its own beside a record; clocks synchronised over the network keep far within the margin.
  No database transaction stays open across the provider's call: each write is one request of the hub's existing route, so no new route and no new timing.
  The dry run takes none, a session cannot write the record anyway (the hub's `human_only`), and while the organization's KAS login is off (the user's own login) there is none, as before.
  `credentials set-kas` and the web's store keep a reservation whose `until` lies ahead when they replace the login, and drop one that passed; `credentials show-kas` names a running one (`takeover` `{by, until}`).
  They keep none of a record that does not open on the client; a failed read of the hub (the log, the key wraps, the hub unreachable) is no such record: the store fails and sends nothing, so a live reservation is never dropped for a passing failure.
  The web's load likewise reports such a failure as a failed read with "Reload", never as a record that does not open.
- Every refusal of a command of one organization names that organization (`org_id`), and its `next` names `--org` with that organization in every command it names (`show-kas`, `set-kas`, `move-kas`, `delete-kas`, `reveal-kas`, `--from-kas`, `org-rotate`);
  `kas_refused` and `kas_incomplete` have a text of their own for the organization's path with `--org` inside each command, and `subscriptions org-rotate` names its organization only in the failures this amendment adds (`org_key_missing`, `not_in_session`; `orgsubs.NAMED_FAILURES`), every other failure of it field for field as before.
  So a follow-up never resolves to another organization of the caller; the own login's `next` (`own_kas`, `must_move`) names the organization it moves to, or `--org <org_id>` to fill in when the tool cannot tell which.
- The key the remaining admins need: the admin who makes an epoch of `OCK` (`org-rotate`, or the first epoch of an organization, which the admin's first `set-kas`, `move-kas` or transfer makes) signs every wrap of it, and a wrap counts only while its signer is an admin (KM-35, vector `cred_org_removed_admin_is_no_wrapper`).
  If that admin leaves or is demoted, every wrap of the current epoch is refused, and no admin opens the KAS login any more and the rotation cannot start.
  The remaining admins get `org_key_missing` whether they hold no epoch at all or still an older one.
  The tool answers it when the record's epoch, or the hub's current epoch named by a refused write (`epoch_stale`) or rotation (`version_conflict`), is above every epoch the admin holds after its wraps are read once more (`agent_platform.orgsubs`, module docstring).
  That holds for `credentials show-kas`, `reveal-kas`, `set-kas`, `move-kas`, `subscriptions mailbox --from-kas` and `subscriptions org-rotate`; the web's load, reveal, store and move answer `ORG_KEY_MISSING` alike (`web/src/core/credentials/orgkas.ts`).
  An epoch that does reach the admin on the second read is a rotation by an admin who stays: that refusal keeps its own answer.
  The safe order: an admin who stays runs `agent-platform subscriptions org-rotate --org <org>` before the admin who made the current epoch is removed or demoted, so the new epoch is made by an admin who stays.
  ADR-1892, "Open questions", holds the finding and the options for the owner; the tool's hint for `org_key_missing` and the web's `credentials.orgkas.key-missing` name the case.

### Private organizations

- The hub treats a private organization like any organization: its only member is its admin, so its `kas` record is that person's in effect.
- The tool's organization without `--org`: only a team organization the caller joined by its own act counts (`trust.agreed`), as for the user's own credentials.
  An organization that admitted the caller (`admit`, ADR-060), or one a replaced agent joined and the person has not confirmed since (ADR-082 section 9.1), is taken only when `--org` names it.
  The web preselects the target of a move by the same rule; such an organization stays an explicit choice there.
- No team organization at all is `kas_org_missing`, and none the caller joined itself is `kas_org_unconfirmed`.
  Of those the caller joined itself exactly one is taken whatever the caller's role there (the hub answers a member that is no admin `404`); among several the only one the caller is an admin of is taken, and an admin of several of them or of none is `kas_org_ambiguous`.
  A private organization is never the default; it is taken only when `--org` names it.

### Order of deployment

- The hub deploys first.
- An agent tool or web client from before against the new hub: `credentials set-kas` gets `403 forbidden` (`org_owned`) and stores nothing; a user's record stays as it is.
  `subscriptions org-rotate` of a tool from before seals the organization's `kas` record again from `program_records` by its header, but it knows only the rule of the current readers: it rotates only while the record's author is still a reader, and once that admin has left, its all-or-nothing rotation is blocked by the record.
  A tool from before also knows no `takeover` field: while a run holds the reservation, its read of the login is `params_invalid`.
  A tool or web client that deletes the organization's login without naming its ID and version gets `400 request_invalid` and deletes nothing; it deletes again once it carries this change.
- **Condition of switching `org_kas` on**: every admin's agent tool (and the web client) has the version that knows the rule of a former admin above; the switch is turned on only after the tools are updated.
  A person switches `org_kas` on for an environment in `src/agent_hub/features.json` only once every admin's tool and the web client carry this change.
- A new tool against a hub from before: the hub names no `org_kas` in `GET /v1/config`, so the tool keeps the user's record as before and the organization's commands answer `hub_refused` (`org_kas_off`); a route the hub does not have answers `404`, which the tool reports as `org_kas_missing`.

## Alternatives considered

- A person sets every password in the provider's web interface and stores it with
  `subscriptions mailbox --mailbox-password-stdin`: the situation the operator asked to end.
- Storing the KAS login in the existing `mailbox` record kind: a KAS login is no IMAP mailbox, and the mailbox list,
  release and `mail.find` would offer it to sessions.
- A device request that runs the takeover on a device: the KAS login would have to be released to devices for a job the
  user's own client can do; the tool already holds the user's key and the record.
