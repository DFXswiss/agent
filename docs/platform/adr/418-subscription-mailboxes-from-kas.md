# ADR-418: Subscriptions take their own mailbox over from the KAS account of the mail provider

Status: Accepted (2026-12-02; operator's request of the same day)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): the `kas` record is opened, and the mailbox it sets is checked, only by the central executor; runner devices of the platform cache no credential record from P6 (§2, §6); devices of an organization keep this decision until D-538-1 (§6).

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

- Only the user's own identity runs it (`vnc.human_only`, reason `owner_only`): it replaces passwords at the provider.
- Targets: `--id <subscription_id>` or `--all-missing` (every further subscription); a candidate is a further
  subscription that opens, has an address to sign in with and no own mailbox.
  Every other one is `unchanged` with its
  reason (`primary`, `unverifiable`, `no_email`, `mailbox_present`).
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

## Alternatives considered

- A person sets every password in the provider's web interface and stores it with
  `subscriptions mailbox --mailbox-password-stdin`: the situation the operator asked to end.
- Storing the KAS login in the existing `mailbox` record kind: a KAS login is no IMAP mailbox, and the mailbox list,
  release and `mail.find` would offer it to sessions.
- A device request that runs the takeover on a device: the KAS login would have to be released to devices for a job the
  user's own client can do; the tool already holds the user's key and the record.
