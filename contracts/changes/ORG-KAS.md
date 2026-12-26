# ORG-KAS – contract changes of the organization's KAS login

ADR-027 section 3, additive; ADR-418 and ADR-1892 as amended on 2026-12-23 (the owner decision of that day: the KAS login of the mail provider belongs to the organization, and every active admin has access to it without a grant per person).
Everything new is behind the features `org_kas` and `org_subscriptions`, both on (`config.response.json`); with either off, nothing new is stored, moved or shown and a user stores a `kas` record as before.
The organization's KAS login is on exactly while both features `org_kas` and `org_subscriptions` are on: the hub, the agent tool and the web apply this one rule, and with either off everything behaves as with `org_kas` off (below, "the switch" means both).
A record of an organization stored while the switch was on stays stored: it is listed in `program_records`, sealed again by every rotation, kept from sessions (a session's rotation stays refused while it is held) and blocks a company write of a new epoch while its author left (`org_rotate_first`, below), and `subscriptions org` names it.

## API (`api/`)
- New `GET /v1/orgs/{org}/kas` (`org-kas-get`, read log `read.org.kas`): the organization's sealed `kas` record and `updated_at`, for every active admin and an admin's agent that is not paired to a platform session; `404 not_found` without one and for anybody else.
- New `PUT /v1/orgs/{org}/kas` (`org-kas-put`): `{record, expected_version}` -> `{version}`, an active admin (its identity or its own-identity agent, never a device) stores or replaces it, sealed under the organization's current credential key epoch, author the caller; audit `credential.put` with `owner_kind` `org`.
- New `DELETE /v1/orgs/{org}/kas` (`org-kas-delete`): the query parameters `record_id` and `version` of the record the client showed, both required, `version` a decimal from 1 to 9007199254740991 as the hub takes it (`400 request_invalid` otherwise); another stored record or version is `409 version_conflict` with `detail.expected`, nothing deleted or audited;
  audit `credential.delete` with `owner_kind` `org`.
  A tool or web client that names neither (none exists outside this pull request, since the route is new) gets `400 request_invalid` and deletes nothing.
  The tool and the web refuse to delete a record that opens on them and holds a live reservation of a takeover (`kas_takeover_running` with `until`) before they send it; the hub never reads the sealed body and does not check it.
  A record that does not open on the client (for example `org_key_missing`) is deleted by the ID and version in its header, because its reservation cannot be read; the run that held it stops at its next subscription with `takeover_lost`.
- New `POST /v1/orgs/{org}/kas/reveal` (`org-kas-reveal`): `{record_id, version}` -> `{}`, the audit row `credential.reveal` (its target the record ID) of a password the client is about to show, without the value; another record or version than the stored one is `409 version_conflict`, nothing audited; only the person's own identity (`403 forbidden` with reason `human_only` for an agent).
- Every write route of the KAS login (`PUT`, `DELETE`, `move`, `reveal`) reads the admin right again under the organization's lock, so a demotion that commits while the request waits answers `404 not_found` and nothing changes; the rotation decides a session's refusal under the same lock.
- New `POST /v1/orgs/{org}/kas/move` (`org-kas-move`): `{record, expected_version}` -> `{version}`, the caller's own `kas` record becomes the organization's in one statement (same ID); `409 conflict` with reason `exists` while the organization holds one; audit `credential.delete` (`owner_kind` `user`) and `credential.put` (`owner_kind` `org`).
- The `kas` record shares the readers of the organization's credential key, the right `org:admin` and the `404` rule of ADR-1892; the hub keeps no stored verdict for it (a verdict places sessions on subscriptions, and no session uses this record); the clients, tool and web, verify its author with the rule of a former reader of ADR-418.
- Every one of them answers `404 not_found` for a member that is no admin, a former admin, an admin of another organization, an unknown or malformed organization, and while the feature `org_subscriptions` is off.
- Never to a session (the owner's order of 2026-12-23): an admin's agent paired to a platform session (the hosted orchestrator's or a session's agent) gets, after the 404 rule, `403 forbidden` with reason `human_only` on every one of these routes; `GET /v1/orgs/{org}/subscriptions` leaves the `kas` item out of `program_records` for it.
  `POST /v1/orgs/{org}/credentials/rotate` is `403 forbidden` `human_only` for it while the organization holds its `kas` record (without one its rotation is the one of before).
  The key cannot enforce this, because an admin's agent reads the organization's key; the hub's routes do, so such an agent never receives the sealed record.
- `PUT /v1/me/credentials/kas` is `403 forbidden` with reason `org_owned` while both `org_kas` and `org_subscriptions` are on (with either off it stores the user's record as before); a user's stored record stays readable (`GET`), deletable (`DELETE`) and is rotated with the user's `CK` as before.
- `org-subscriptions.response.json`: `program_records` may hold the organization's `kas` record too (kind `kas`, at most 2 items): a client seals each item again with every rotation of the organization's key, by its header, and shows only the kinds it knows.
- `org-credentials-rotate.request.json`: `records` takes one more record (222), the organization's `kas` record.
- `github-identity-put.request.json`: a company write with `key` (a new epoch of the organization's credential key, which seals no other record again) is `409 conflict` with reason `org_rotate_first` while the organization holds its `kas` record whose author (an admin or an admin's agent) is no reader of the organization's key any more.
  Nothing is stored then, and an admin who stays rotates first (`POST /v1/orgs/{org}/credentials/rotate`).
  A client opens a former author's record only under the newest epoch it holds, so without the refusal that write would leave the record unreadable and block every rotation; without a `kas` record nothing changes.

## Credential body (`credentials/kas.json`)
- An optional field `takeover` `{by, run, until}` (two UUIDv7 and a time): the reservation of the organization's login by one running `subscriptions mailbox --from-kas`, written with the record's versioned `PUT` (`expected_version`), so of two admins only one holds it.
  No secret, never shown with the password; a store by the tool or the web keeps one whose `until` lies ahead and drops one that passed; it keeps none of a record that does not open on the client, and the run that held it stops at its next subscription with `takeover_lost`.
  A client from before refuses a body with it (`params_invalid`), which the condition of switching `org_kas` on already excludes (every admin's tool and the web client updated first).
  Its `until` is a real calendar date (no February 30, February 29 only in a leap year), the same set the tool's `parse_time` and the web's `parseTime` take; the fixtures of `credentials/kas` hold the boundary dates, and the tool's and the web's tests read them.

## Web (`06-web.md` section 8.2)
- The organizations' KAS logins on `/subscriptions/access` are the shared overview (a compact row per organization that opens its card, at most ten) with "Show all {n}" to the new full list `/subscriptions/access/kas` (the windowed list `settings.kas`, contracts `enums/ui-views.json`).
  The full list is a route only while both `org_subscriptions` and `org_kas` are on; otherwise its address is the not-found page.

## Common (`common.json`)
- The error detail `reason` takes `org_owned`, `human_only` and `org_rotate_first`.

## Audit (`audit/`, `enums/audit-actions.json`)
- New action `credential.reveal` (`audit/credential.reveal.json`: `kind` `kas`, `version`, `owner_kind` `org`) and the read action `read.org.kas`.

## Agent tool (11-agent-access.md section 8.4, `agent_platform.orgkas`)
- `credentials set-kas --login [--org]` stores the organization's record while `features.org_kas` and `features.org_subscriptions` are both on (else the user's own as before); `show-kas`, `reveal-kas` (the person's own identity only, after `POST .../kas/reveal` answered), `move-kas` and `delete-kas` take `--org`, else the only team organization the caller joined itself.
- `subscriptions mailbox --from-kas [--org]` takes the organization's login and subscriptions only and names `org_id` and `own_kas`; `subscriptions org-rotate` seals the `kas` record again and answers `kinds` when it is among the records; `subscriptions org` names `kas` while the organization holds one.
- In a session (`agent_platform.relay`): `show-kas`, `reveal-kas`, `move-kas`, `delete-kas` and `subscriptions mailbox --from-kas` are refused (`not_in_session`);
  `set-kas` is refused there while `org_kas` and `org_subscriptions` are both on (with either off, it stores the user's own record as before), and `subscriptions org-rotate` of an organization that holds its `kas` record (the hub's `human_only`, nothing changes).
- New tool reasons: `org_kas_off`, `org_kas_missing`, `org_kas_login_missing`, `org_kas_exists`, `kas_org_missing`, `kas_org_unconfirmed`, `kas_org_ambiguous`, `kas_org_option`, `kas_not_org`, `kas_unverifiable`, `kas_resign_first`, `kas_not_admin`, `owner_changed`, `mailbox_present` and `address_changed`, and the hub's `org_owned` and `human_only`.
  The last three of the tool's own are the `error_reason` of a `store_failed` row of `--from-kas`.
  `kas_resign_first` is an own record a replaced agent of the user wrote: `credentials rotate --force` signs it again first, then the move; `credentials list` names both in this order in the row's `next`.
  `kas_not_admin` is `move-kas` by a caller who is no admin of the organization, refused before the own record is read; that caller's row of `credentials list` names an admin's `set-kas` and then `credentials delete --kind kas` instead of the move (after the repair alike).
  Only a row of the organization's path names `error_reason`; a `store_failed` row of the user's own login keeps its fields of before.
  A row of `--from-kas` may be `unchanged` `candidate_changed` (also for an address a login replaced meanwhile) or `failed` `reread_failed` (its second read failed; nothing sent for it, the next subscription goes on).
- `--from-kas` on the organization's path reserves the organization's KAS login for its run (the body field `takeover`, below).
  It is taken before the subscriptions, the mailboxes in use and the mail accounts are read, and checked before every subscription: only the first write creates it, a record without the run's own reservation is lost.
  A live reservation of another run is `hub_refused` `kas_takeover_running` with `until` before anything reaches the provider, and a run that lost its reservation marks the remaining subscriptions `failed` `takeover_lost` (nothing sent for them).
  `delete-kas` names the record it read by ID and version and is refused with `kas_takeover_running` while a run holds a record that opens on the caller (one that does not open is deleted by its header, above).
  `show-kas` names a running one (`kas.takeover {by, until}`); new tool reasons `kas_takeover_running` and `takeover_lost`.
  A check or renewal of the reservation that fails itself stops the run as well: the remaining subscriptions are `failed` `reservation_check_failed` (with `error`, `hub_error`, `error_reason` as given, `password_replaced` false), the ones before keep their results, and the run ends as `kas_incomplete` (new row reason `reservation_check_failed`).
  The provider is called with the login of the body the reservation was written into.
- Every refusal of a command of one organization carries `org_id`, and its `next` names `--org <that organization>` in every command of it (`errors.PlatformError.to_json` fills `<org_id>`; `kas_refused` and `kas_incomplete` take a text with `--org` inside each command, `errors.NEXT_FOR_ORG`);
  `subscriptions org-rotate` names its organization (`org_id`, `--org` in `next`) only in the failures this change adds, `org_key_missing` and `not_in_session` (`orgsubs.NAMED_FAILURES`), and every other failure of it is field for field the one of before;
  `own_kas.next` and `must_move`'s `next` follow one rule (`orgkas.own_step`): an admin of the organization `move-kas --org <org>`, a caller who is no admin there an admin's `set-kas --org <org>` and then `credentials delete --kind kas`, and a record a replaced agent wrote `credentials rotate --force` first;
  the admin role comes from the `GET /v1/me` the command read to resolve the organization (no further request; with `--org` the hint follows the organization's route, which the hub answers admins only).
- With the switch off (or against an older hub) every answer, `next` text and error of the tool's existing commands is the one of before, with the three exceptions below; only the new commands and `--org` answer `org_kas_off`, and `subscriptions mailbox --org` without `--from-kas` answers `invalid_argument` `kas_org_option` (before, the parser refused the unknown option).
- The first exception, whatever the switch says (ADR-1892, open questions; `agent_platform.orgsubs`): when an epoch of the organization's key lies above every epoch the admin holds, `subscriptions org-rotate` answers `hub_refused` `org_key_missing` instead of `epoch_stale`, `author_not_writer` or `version_conflict`.
  In that case `subscriptions org` (a row's `unverifiable`), `subscriptions login`, `mailbox`, `rename`, `note`, `logout` and `use` with `--id` (`hub_refused`) and `subscriptions transfer --back` (an item's `failed` reason) name such a subscription `org_key_missing` instead of `epoch_stale` or `author_not_writer`, with a hint of its own; everything else is as before.
  The web's views of the organization's subscriptions are unchanged; only the KAS card names the case.
- The second exception, whatever the switch says (`agent_platform.relay.not_in_session_next`): the `next` of `not_in_session`, which lists the commands a session refuses, names the new commands and ends with the refusals of `set-kas` and `org-rotate` (`relay.ORG_KAS_IN_SESSION`); the text is built without an account, so it cannot read the switch without a call to the hub in the refusal's path.
- The third exception, with the switch off: `credentials set-kas` and `subscriptions mailbox --from-kas` read the switch (`GET /v1/config`) after their own checks of the arguments and before their first call of before.
  `set-kas` checks its login and password first (`orgkas._check_login`): for an invalid one the handler sends no switch or credential request and answers `invalid_argument` `kas`, as before; the account preparation every writing command runs before its handler (`commands.with_account`, `upkeep.around`) runs as before.
  A failure of that read is answered as it is (for example `hub_unreachable`), where before the next call to the hub failed instead, usually with the same answer.
  Both fields are read from that one answer: an absent `features`, an absent `org_kas` or `org_subscriptions` and `false` are off.
  A present `features` that is no object or a present `org_kas` or `org_subscriptions` that is no boolean is `hub_refused` `response_invalid` before any owner is chosen (`orgkas.org_kas_on`), because the switches choose between the organization's login and the user's own.
  `credentials list` reads the switch only while it holds an own `kas` row and keeps its answer of before when that read fails.
  With the switch on it reads `GET /v1/me` once, for the organization and the admin role of the move, and keeps its answer of before when that read fails as well (`orgkas.mark_own`).
  A second read of the wraps after a failure (`org_key_missing`, the hub's `epoch_stale` or `version_conflict`) that fails itself keeps that failure as the answer.
- Once an organization holds its `kas` record (stored only while the switch was on), `github connect --org` answers `hub_refused` `org_rotate_first` (new tool reason, the hub's; with `org_id`, its `next` names `agent-platform subscriptions org-rotate --org <org_id>` by an admin who stays) while that record's author left; without a `kas` record it is as before.

## Order of deployment
- The hub deploys first.
- A tool or web client from before against the new hub: its `credentials set-kas` gets `403 forbidden` (`org_owned`) and stores nothing; it knows no route of the organization's KAS login.
  Its `subscriptions org-rotate` seals the organization's `kas` record again from `program_records` only while the record's author is still a reader of the organization's key: it knows only the rule of the current readers, so once the admin who stored the record has left, its all-or-nothing rotation is blocked by the record.
- Condition of switching `org_kas` on: every admin's agent tool and the web client are updated first (they know the rule of a former admin, ADR-418 as amended: the author may be a former admin or admin's agent, never a device, and only under the newest epoch the client holds).
- A new client against a hub from before: the routes answer `404 not_found` (unknown route), `GET /v1/config` names no `org_kas` (off), so the client keeps the user's record as before and moves nothing.
