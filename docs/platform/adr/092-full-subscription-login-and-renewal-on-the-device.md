# ADR-092: Further Claude subscriptions sign in with the full login – renewal by the measuring device

Status: Accepted (2026-11-25)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): login and renewal run in the central executor, not on a runner device of the platform; devices of an organization keep this decision until D-538-1 (§6).
Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) (2026-12-08, rule E-73): §5 - the hub keeps the block of a refused access, moves the session and writes the audit row `renewed`; the runner reports the refusal and renews only the ordered access.
Amended by [ADR-538](538-a-runner-is-only-hardware.md) section 5a (2026-12-27, pull request #3401): a token file is no access any more, so §5 holds for records only.

- [KONZEPT](../KONZEPT.md): [E-30](../KONZEPT.md#e-30), [E-31](../KONZEPT.md#e-31), [E-25](../KONZEPT.md#e-25)
- Deviates from DESIGN.md: no
- Summary: Further Claude subscriptions sign in with the full login (`claude auth login`, access and refresh token, the plaintext store in the login's own directory, never the keychain) instead of a setup token, so their quota is readable; renewal by the device that measures the owner, stored sealed before it is written; `invalid_grant` → log in again

## Context
- Rules [E-30](../KONZEPT.md#e-30) (an overview of the quota of every subscription) and [E-31](../KONZEPT.md#e-31)
  (every subscription logged in centrally, nothing on the user's computer).
  [ADR-090](090-every-subscription-logged-in-centrally.md)
  logs further subscriptions in with `claude setup-token`.
  Such a token carries only the scope `user:inference`; the
  usage endpoint (`GET /api/oauth/usage`, 05-runner §10.6) needs `user:profile` and answers `403 permission_error`
  (several independent public reports).
  Every further subscription would show "not readable".
- The ordinary login of Claude Code (`claude auth login --claudeai [--email <address>]`, pinned 2.1.330) yields an
  access token with `user:profile` and `user:inference` (the token the usage endpoint answered in LIVE-03 and in
  operation) and a refresh token; the access token lives for hours.
- Probe of the pinned program on the test device up to the code input, without an account (KOR-71 report): the URL it
  hands to `BROWSER` redirects to `http://localhost:<port>/callback` (useless for a user who is not at the device);
  the screen shows a second link under `If the browser didn't open, visit:` (a short `https://claude.ai/oauth/authorize?…`
  link, also as an OSC 8 hyperlink) with the prompt `Paste code here if prompted`; that link leads to the code page.
  The program looks up the macOS keychain with `security` found through `PATH` (`find-generic-password … -s "Claude
  Code-credentials-<hash>"`) and keeps a plaintext store `$CLAUDE_CONFIG_DIR/.credentials.json` (`claudeAiOauth`:
  `accessToken`, `refreshToken`, `expiresAt` in ms, `scopes`, `subscriptionType`, `rateLimitTier`).
  It renews with
  `POST https://platform.claude.com/v1/oauth/token` (JSON `{grant_type: "refresh_token", refresh_token, client_id,
  scope}`, client ID `9d1c250a-e61b-44d9-88ed-5944d1962f5e`) and keeps the old refresh token when the answer carries
  none.
  It offers no command that renews without starting a session; `CLAUDE_CODE_CUSTOM_OAUTH_URL` is refused
  ("not an approved endpoint"), so the program cannot be pointed at a double.

## Decision

### 1. Login (`claude.login` with `subscription_id`)
- A login **with** `subscription_id` (manual and automatic) runs `SUBSCRIPTION_LOGIN_ARGV` (new setting, default
  `["claude","auth","login","--claudeai"]`), with `--email <address>` appended when an address is known (the address
  of an automatic login, else the address the record already holds).
  Without `subscription_id` nothing changes: the
  primary record keeps `LOGIN_ARGV` (`claude setup-token`) and its form.
- Same mechanics as the relay (05-runner §11.2): PTY, private `HOME`/`CLAUDE_CONFIG_DIR`/`TMPDIR` below
  `tmp/login-<request>`, allow-list environment, `BROWSER` pointing at the capture helper (so the device never opens
  a browser), cleanup on every path.
  The link answered to the user is the one **on the screen** after
  `If the browser didn't open, visit:` (rows joined, checked like every authorize URL), not the captured one.
  The
  automation (§11.3) opens the same link.
- **Keychain never written:** the login's `PATH` begins with a private directory holding `security`, a script that
  answers lookups and deletes with 44 (not found), refuses everything else with 1 and writes nothing.
  Every keychain access of the program goes through `security` in `PATH`.
  Measured with 2.1.330 on 2026-11-30 past the code input: a failed lookup stops the program
  ("Couldn't save your login …", exit 1); not found (44) for lookup and delete plus a refused write keeps the
  plaintext store.
  When `.credentials.json` is missing after the program
  ended, the login fails (`token_invalid`); nothing is read from anywhere else.
- After the code the program must **end** with status 0 within `token_wait`; the runner then reads
  `$CLAUDE_CONFIG_DIR/.credentials.json` (`O_NOFOLLOW`, regular file, at most 64 KiB) and, when present, the
  address of `$CLAUDE_CONFIG_DIR/.claude.json` (`oauthAccount.emailAddress`).
  A login is taken only when `scopes`
  contains `user:profile` **and** `user:inference`; otherwise `scope_missing` (the existing failure code; next step: log in
  again with the Claude subscription, not with a Console account).
- The record body (`contracts/credentials/claude_subscription.json`, additive) gets the kind `oauth_login` and
  `token` (access token), `refresh_token`, `expires_at`, `scopes`, `subscription_type`, `rate_limit_tier`, besides
  `email` and the kept `name`, `note`, `use`.
  All of it is sealed under the owner's `CK` like every record (the owner's
  clients may open it, as for every credential; they keep fields they do not know when they write).
  Records with a setup token stay valid ("not readable", with "log in again").
  The agent tool keeps every body field
  it does not know when it writes a record (a later version may add fields); the web client checks a closed list of
  fields (its design) that now includes those of the full login, and keeps them when it writes.

### 2. Renewal by the measuring device
- Only the device that measures the owner (`quota_poll_owners`, the elected device of 05-runner §10.6) renews, in
  the `quota` task (every 30 s): a record of kind `oauth_login` with **both** tokens is renewed `RENEW_BEFORE_S`
  (1800 s) before `expires_at`, and at once when the usage endpoint answers `401`.
  The record is fetched anew first
  and renewed only when that fresh version is still due (a newer login is left alone).
  Request: `POST CLAUDE_TOKEN_URL` (setting, default
  `https://platform.claude.com/v1/oauth/token`), JSON `{grant_type, refresh_token, client_id: CLAUDE_OAUTH_CLIENT_ID
  (setting), scope}` (the record's scopes), 30 s, no redirects.
  The answer itself may take 60 s (added by #5754, for both agent programs): the provider may have replaced the refresh token by then, and an answer that is given up loses the only copy of the new one.
  More is not given, because the renewals of a round wait for each other, and nothing smaller helps: a second request with the same refresh token is what ends a login.
- **Crash-safe order:** the answer's new access and refresh token are first sealed as the next record version (under
  the newest `CK` epoch, author the device) and stored in the runner's store (`runner.subscription_renewal`: the
  sealed new record and the sealed record it replaces – ciphertext only); then `PUT /v1/device/subscriptions/{id}`
  without a request writes it; only after the hub confirmed it is the row deleted.
  While such a row exists, the
  device writes it again on every tick and never calls the token endpoint for that record.
  A crash between the
  provider's answer and the store loses the new refresh token (the next renewal gets `invalid_grant` → "log in
  again"); there is no earlier moment at which it could be stored.
- **Concurrent writes:** a `version_conflict` (the owner renamed it, changed its use or logged in again
  meanwhile) opens the current record: if it still holds the refresh token the renewal used, or its version is the mark `relogin` that directly replaced the renewed one (the race of a moved measuring duty), the new tokens are merged into it (its name, note, use win) and written as its next version; otherwise a newer login or a logout won and the row is
  dropped.
  The mark alone decides nothing (corrected after #3714): a login stored in between may be the one the provider refused, and its mark is no word about the renewed one.
  Nor do two records without a refresh token: after a merge into a mark the next conflict may be a logout.
  Both programs share the one rule (`agent_runner.quota.renewal.follows`).
  The price: a renewal that meets a mark written after a rotation or an edit is dropped, and the login asks for a person once more.
  `404` drops the row.
  Transport errors and `forbidden` keep it.
  The row is sealed anew under the newest
  epoch on every try (a key rotation meanwhile does not strand it).
- **Answers:** `invalid_grant` (400) → the device writes the next version without `token` and `refresh_token`,
  with `relogin: "renewal_refused"` – only while the current record still holds the refused refresh token (after a
  `version_conflict` it reads the record again; a newer login or renewal is never marked); the record is then "not
  logged in" and the overview and `subscriptions list` show "log in again".
  Another record that took the place of the refused one is left as it is, also with the same refresh token: its access
  token may still work, and a dead refresh token shows by the record's own renewal, at the cost of one more request.
  Other 4xx/5xx, a malformed answer or a
  network error → retry after 60 s (`RETRY_S`), until a valid answer or `invalid_grant`.
  An answer with a usable
  access token (and a usable or no refresh token) is never discarded for a secondary field: an `expires_in` out of
  form counts as 3600 s, scopes out of form are left out.
- **Why a renewal was refused** (added by #5754, for both agent programs): the log line of a `400` or `401` names the status, one word of a closed set and whether an earlier request for the same login got no answer, never the provider's text.
  The words are `expired`, `revoked`, `replaced`, `not_found` and `unknown`; an answer that fits none of them, or several at once, or that denies anything beside what it names, is `unknown`.
  The words are logged only: `quota.need` is a closed contract whose causes say what a person has to do, which is the same for each of them, and `relogin` is a fixed word older clients check.
  The note of an unanswered request is kept in memory, so `unanswered=yes` proves one and `unanswered=no` proves nothing: a restart, another device or a new version of the record forgets it.
- **The end of a login** (added by #5754, for both agent programs): the record keeps when the login itself ends as `login_ends_at`, where the login's store (`refreshTokenExpiresAt`, ms) or the answer of a renewal (`refresh_token_expires_in`, seconds) tells it.
  Both names are taken from public descriptions and were not verified against a live answer; an absent field, or one out of form, changes nothing and the record keeps the end it has.
  An end that is less than 7 days away when it is first told is not taken: it would be the one of a refresh token that every renewal replaces, not of the login.
  The field is sealed with the record, and the web client and the agent tool show it from there, also of a login whose renewal was refused.
  The hub cannot open the record, so the measuring device tells it the time with every reading (`quota.login_ends_at`), and the lists of a person's and of an organization's subscriptions name it as `login_ends_at`.
  It is a time and no secret; the hub keeps it only for the version the device read, and a new login or a logout ends it until the next reading.
- **An end that is near is told before it comes** (added by #5754): the measuring device reports the need `login_ending` with the blocker `manual` once the end is as near as the hub says (`subscriptions.login_ends_lead_s` of the device state, 5 days).
  The lead is the hub's, as every limit that decides something ([ADR-820](820-a-device-decides-nothing.md)); a hub that names none hears nothing.
  The need stands behind every other one: the device reports it only after the usage endpoint took the token of that very version, and at the hub a refused reading and a block by the provider go before it.
  The hub decides that, not the device: a device that was away may go by a reading from before the refusal another one reported.
  So the need follows any other cause only when the hub holds a reading that worked after it and after the record's last write, or the record holds a login written after it and the device read that version.
  A new key or an address is a new version with the same login, so it proves nothing.
  The device never learns that the hub left the need out, so it repeats it every 900 s while it lasts.
  The login still works: the subscription stays in service, the monitoring does not count it and the platform starts no login of its own for it, because a wrong time would log the record in again and again.
- **Hub:** `PUT /v1/device/subscriptions/{id}` without `request_id` is also allowed when the record is a non-primary
  subscription of the owner and the device is the one that polls the owner now (`polls_for`, the rule of the
  `quota` items) **or wrote the stored version itself** (it finishes a renewal it began before the measuring duty
  moved – the duty moves back to the smallest online device as soon as it returns); the new version is under the
  current epoch (`put_identity`).
  The runner writes such rows on every tick, also for owners it no longer measures.
  (ADR-538 step P2, 2026-12-11: once a central executor that takes the measurement is eligible for the owner, a
  platform device that only wrote the stored version may no longer write; it hands its row sealed to the central
  executor, which writes it - 03-api.md §4.16a.
  A device of an organization keeps this rule.)
- **Log out** (`subscriptions logout`) drops `token` **and** `refresh_token` (and `relogin`), so no device renews a
  logged-out subscription.
- **One claim per renewal** (added by #3714): the election can move while a device asks the provider, or between its reading and its renewal, and two requests with the same refresh token can end the login.
  So the elected device claims the renewal at the hub right before the request (`POST /v1/device/renewal-claims`, `agent_hub.credentials.claims`), for the version it opened and for either agent program, primary and further records alike.
  Nobody else gets a claim on the record for 15 minutes, whatever became of it.
  The device of a claim may write its renewal for 7 days whatever the election says by then, so a renewal that waited for the hub wins over the mark `relogin` of the device that took over.
  **A claim is for one login, not for the record** (corrected after #3714, where it allowed any write of the record for 7 days).
  Its version is the login's: a write that keeps the login takes it along (`claims.carry`) - the rotation of a credential key, an edit with `same_login` of any record of either program, and for the claims of the other devices what a device wrote without a request (a re-seal, a renewal, a mark).
  A login the platform makes itself comes without a request too, but names the account's address, and ends them.
  A renewal the provider gave ends the older claims of the other devices (added 2026-12-29): their requests with the replaced refresh token were made before and got none.
  The device says so (`renewed`), because the hub cannot tell that write from the mark of a refused renewal, after which an older claimant may hold the only valid login.
  Every other write ends it: the first write of its own device, a login or a logout of a person, a login on a device, a new owner, and any edit of which the hub cannot tell that the login stayed, a changed release among them.
  The hub cannot open a record, so in doubt the claim ends: at worst a renewal is lost that waited while the election moved, and the owner logs in again.
  The right of the device on the owner is asked at every write, so a device that lost it writes nothing, and its claim holds no move of the record either (`claims.outstanding`, added 2026-12-29).
  **A refresh token is not sent a second time while its answer may exist elsewhere** (decided after #3714).
  A claim whose login is still stored means that its device may hold a renewal it could not write yet, after a crash or without a connection.
  So no other device gets a claim for 24 hours (`claims.UNANSWERED`), also not after a re-seal; before, the elected device took over after 15 minutes and its refusal marked a login whose new tokens were waiting.
  After 24 hours it takes over, so a device that never comes back leaves no login dead, and a person can log in at any time, which ends the wait.
  The same device may ask again at once: it wrote no answer into its store, so nobody holds one.
  A device whose request ended without a new login - a refusal, another answer, a broken connection - or was not made gives its claim back (`returned: true`), and the next elected device may ask at once.
  The return names the claim (`claim_id`, a new one with every claim, which a write that moves the claim on leaves as it is): a return that arrives after the same device claimed again would otherwise end the newer claim while its request is under way.
  The ID carries the time of its claim, and the return counts only while the row has that time, so a claim that a hub of an earlier release granted again, after a set-back, does not end with the former ID that release leaves in the row.
  Bounds considered: no takeover at all leaves a login dead with its device; 15 minutes loses the renewal of every device that is offline for longer; 24 hours is the wait this decision uses after a refused renewal as well (`renewal.REFUSED_AGAIN_S`).
  **Nobody claims a record while a renewal of it that the hub opened again waits** (added 2026-12-29, ADR-538 section 7): that renewal may hold the only refresh token the provider still takes.
  An executor of a release before, elected after an owner's edit, asked with the replaced one, was refused and wrote the mark `relogin`; the waiting renewal then ended as `superseded` and its token was lost.
  The central executor that carries the renewal out writes it without a claim, and its confirmation ends the wait.
  The wait counts for 7 days from the moment the renewal was opened again (`claims.FINISH`), the time after which the hub gives up every other renewal that was not written; the 24 hours of an unanswered claim end while such a renewal still waits for an executor that compares, and no bound would leave a record blocked for good.
  Only a copy somebody can still open holds (added by #4419): one sealed to the valid certification of its executor, or one whose sender may still hand the renewal over for the new certification.
  The hub sees the sender's own row only by what comes of it.
  A copy stored after the reopening shows that the sender had the row then, and holds for the 7 days.
  Any other copy its executor cannot open holds for 24 hours (`claims.UNANSWERED`, the wait for a renewal only a device holds) from the reopening, the executor's newest certification or its newest central certificate, whichever is latest.
  It holds nothing once a newer copy for the same executor is there, or once the sender may not hand the owner's renewals over any more.
  Bounds considered: none at all would give a claim in the minutes between a new certification and the sender's new copy; 7 days blocked a valid login for a copy nobody can open.
  A login whose refresh token is still valid does not lose it: the runner takes the refusal for a passing failure, asks the provider for nothing and marks nothing, and renews once the wait ended.
  Its access token can expire meanwhile, and its sessions then wait as well, at most until those 7 days ended.
  So a record that proves a later login is not held back: the device that claimed the replaced version wrote the stored one, or a claim on the stored version was given since the renewal was opened again, or a device stored a login it made there (`claims.logged_in`).
  Since #4419 a claim on the stored version proves it only when it was given after the waiting copy was stored and after this rule began, which is when hub migration `20261229133000_renewal_reopened_at` was applied (`hub.schema_version.applied_at`): the hub of before gave a claim whatever waited.
  A proof missed that way delays a valid login by at most those 7 days; a wrong one can lose the only refresh token.
  An owner's own write after that takes the proof away, because the hub cannot tell an edit from a login in it.
  The move of the record to another owner waits by the same condition (`claims.reopened_waits`, `in_use`).
  Without a claim the provider is not asked, and nothing is reported of the login.
  Towards a hub without claims the runner reads its state anew right before the request and renews only while that answer names it.
  When that answer announces the claims, because the hub was replaced since the round began, it claims.
- **Nothing between the answer and the store** (added by #3714): from the provider's answer to the row nothing runs that may fail but the storing itself, for both agent programs.
  The key is read before the request, and the mark of a renewal after a `401` follows in a transaction of its own.
- **A stop of the daemon cancels no renewal under way** for as long as its supervisor waits (`agent_runner.lifecycle.SUPERVISOR_STOP_S`, 7 s from the signal): the request and the storing of its answer go on, and no request begins while the daemon stops.
  This holds for both agent programs and for every round of the task `quota`: the regular one, the one after a `429` (`quota.after_limit`) and the one after a login (`quota.after_login`).
  The last two run outside the supervisor, so the task `quota` ends them and waits for them before it ends itself (`after_limit.end`).
  After these 7 s the request is cancelled, so an answer that comes later is lost, because a stop ends within 10 s (05-runner.md section 1.1).
- **Never** is a login of another computer read, copied or renewed: the runner renews only records created by a
  login on a platform device (kind `oauth_login`).

### 3. Measuring and sessions
- The usage endpoint is read with the current access token every 900 s (05-runner §10.6) – all windows, no model
  call, no consumption.
  Setup-token records stay as they were ("not readable").
- Sessions (shared subscriptions, ADR-090 §3) get only `token`, the access token – never the refresh token.
  A renewal
  is a new record version: every device that uses the subscription re-reads it (`credentials` hint) and provisions the
   bound sessions anew before the old token expires.
  "Without an interruption" did not
  hold: the provider revokes the former access token with the renewal itself, not at its expiry – see §5.

### 4. Tool and overview
`agent-platform subscriptions list` shows `expires_at`, `plan` (`subscription_type`, `rate_limit_tier`) and the
status `relogin` (with `next`: `subscriptions login --id …`) for a record the device could not renew; for a further
record, `not_logged_in`, `login_needed` and `check_needed` also name `next`.
The web overview (KOR-68) shows a record without token as "not logged in" with "Log in now".
(Amended 2026-12-28, owner order of 2026-12-27, pull request #3721: `plan` is shown for a login of every provider and is never null.
A Claude record holds the plan; a ChatGPT login's access token names it (claim `chatgpt_plan_type`), as of the token's last renewal, and names no tier.
A login that names no plan has the type `unknown`.)

### 5. Addendum (HOT-26): a session survives the renewal of its access
**Finding.**
A regular renewal of a subscription (three hours before expiry) ended the running turn of a session on
it within seconds: "OAuth token revoked · Please run /login", and a prompt that waited met the same fate.
The runner
provisioned the new token right after (`credential_renewed`), but the session stood still until a person wrote
"continue".
The provider revokes the former access token **at the moment of the renewal**, so every renewal hits
every session that still holds the former token – on the measuring device and elsewhere, for the full logins of §2 (until 2026-12-27 also for
the operator's token files that were replaced from outside).

**Decision.**
A refused access is one more cause of the existing fallback flow (ADR-081 §4, step `model_fallback`),
not a second mechanism (05-runner §10.7):
- **Detect.**
  The gateway's `usage` record with status `401` of a main session on a subscription (own or operator
  pool) marks the session refused (`model.revocation`, daemon memory: time, provisioning stamp, access label – never a
  token) and holds its prompts at once (`billing.pause.deferred`), so a waiting prompt does not run into the dead
  token.
  A later `2xx` of the session ends the mark (Claude Code retried successfully).
- **Continue.**
  Once the turn has ended (`idle`) and the credit allows it, the step renews the session's provisioning
  by the existing rules (`model.gateways.refresh`: the renewed record or file of the same subscription; a file refused
  outside the 60 s grace is blocked and the session moves to another usable file of the pool, ADR-052) and, as soon as
  a valid access is there – a provisioning other than the refused one, or one that arrived at most 60 s before the
  refusal – hands the session one fixed sentence ("The platform renewed this session's model access; the last request
  was refused with the former access.
  Continue the interrupted work.", stable prompt ID per refusal and try).
  The
  held prompts follow in their order.
  No person is needed; the session is never suspended for it.
  (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6, 2026-12-08: the runner blocks no
  file and moves no session to another file of the pool.
  It reports the refusal as an observation; the hub keeps the
  block (`hub.access_limit`) and decides which access the session runs on next.
  The runner renews the provisioning of
  the ordered access only, never of another one, and settles the refusal as soon as the hub's order names another
  access, a wait or none.)
- **Bounded.**
  At most 3 continuations without a successful answer in between; no valid access within 300 s; or the
  session ended: the refusal is given up, the error stays visible as before and the held prompts are delivered.
- **Told.**
  The runner writes the audit `session.model_switched` with the new cause `renewed` (metadata only: access
  before and after – often the same –, the model, `until: null`), only towards a hub with `model_fallback.api >= 2`;
  the task shows the quiet line "Zugang erneuert – weiter (…)".
  The hub creates no notification for it.
  (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6, 2026-12-08: the hub writes the
  audit `session.model_switched` with the cause `renewed` itself, when the stored record ends the block of the own
  subscription or another subscription of the organization takes the session; a runner that carries out access
  orders sends no such row.)
- **New access first, where possible.**
  On the device that renews (the measuring device of §2) the new access token
  goes to the sessions first: right after the answer is stored (§2 "crash-safe order"), before the hub write, the
  pool's entry `sub-<id>` takes the new token with the identity of the coming record version and the sessions bound to
  it are provisioned at once (`model.gateways.hand_over`).
  The time in which a request can still carry the former
  token shrinks to the time of the exchange and one provisioning.

**What cannot be done.**
The former token cannot stay valid until the sessions have the new one: the provider revokes
it with the exchange, and the exchange alone yields the new token.
Requests that are in flight at that moment, and
every session on another device (it learns of the new version through the `credentials` hint and the next refresh of
the pool, seconds later), can still be refused – the continuation above is the net for them.
The same holds for the
owner's own subscription.
(Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6, 2026-12-14: a refusal of a further subscription names the record version the session's gateway held, so the hub blocks nothing for a refusal of the former token once the renewed version is written, and blocks only the former version for one that arrives before the write.)
The marks live in memory only: a daemon restarted between refusal and continuation leaves
the session as before HOT-26 (the error is visible, the next prompt is delivered); writing them to
`runner.model_pause` would replace the row of a quota pause of the same session and lose its `released` cause.
Subagent sessions are not continued here: a turn that ends with this error fails the child as before.
(Amended
2026-12-08, FIX-02 later change; it read "like a used-up access ends them" before: a used-up access no longer ends a
subagent, its turn is continued by `model.retry` once the access is free again, ADR-081 §4 point 4.)

**Same class: a restarted session with an old token.**
A session ended because of "Please run /login" and started
again failed at once with "401 OAuth access token has expired", although every subscription token at the hub was
valid and renewed.
Two holes, both closed:
- The pool read a shared subscription again only when the device's *cached* record version changed.
  A device that
  missed the `credentials` hint of a renewal kept handing every new or resumed session the expired token.
  Now the
  device's copy is not trusted beyond its token: when its `expires_at` passed (less 60 s) or the provider refused the
  content (`401`/`403` block), the record is fetched from the hub before the entry is used again (at most every 60 s);
  while the hub has nothing newer, an expired entry is no entry.
  A renewal on this device (`hand_over`) drops the
  former expiry.
- Claude Code keeps a login of its own in `$CLAUDE_CONFIG_DIR/.credentials.json`; it would win over the gateway's
  access.
  A suspended sandbox resumed in place and a session restored from its checkpoint under its own ID keep
  `home/.claude` (the checkpoint itself never carries credentials).
  The guest now removes that file at every create,
  resume and restore (`sessions.forget_logins`, without following a link), so no start brings an old login back.

**Same class: a subscription that does not cover the model.**
A move after a `429` brought a session that must run on
one model to a freshly added subscription whose plan did not include that model ("Request rejected (429) · Usage
credits are required for this model"); the session stood still.
Such an answer is now journaled by the gateway as
`refusal: model_not_in_plan` and carried on by the same flow (ADR-081 §4 point 8): remembered per subscription and
model, left out by the pool's choice for that model, the session moved to a subscription that serves its model or –
without one – waiting on its model with the line "kein Abo mit Zugang zu <Modell> frei", never moved to another
model.
Roll-out: runners first (an older runner ignores the new field of the `usage` record), then the guest image.
(Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §3 and §6, 2026-12-08: the hub remembers
the refusal per subscription and model - the reason `refuses_model`, for 6 hours and, for a record, only while its
version is the refused one -, leaves the subscription out of its choice for that model and orders the subscription
that serves the model, or the wait; the runner reports the refusal as an observation and its pool chooses nothing.)

## Consequences
- The refresh token lies, sealed, in the record at the hub (like every credential, readable only with the owner's
  `CK`: the owner's clients and eligible devices).
  It never reaches a guest, a log, a metric or the hub in plaintext;
  the owner's agent tool and browser open it in memory when they change the record (as they open every credential –
  the year-long setup token before), never store or show it.
  Keeping it only in one device's store would lose the
  subscription with that device.
- Two devices could renew the same record only when the measuring duty moved between a renewal and its write; the
  device that renewed may still write it (it wrote the stored version), the conflict rule keeps the newest refresh
  token, and only a token the provider no longer accepts leads to "log in again".
  A duty that moved twice before the
  write can still cost a new login: A renews and cannot write, B measures and is refused (`invalid_grant`, B is now
  the author), and the duty does not come back to A – A's row stays and is refused.
  On the platform there is one
  measuring device in practice; a hub rule that let A write over B's mark would need the hub to know which device
  renewed which version (not done, E-25).
- The exception "the device that wrote the stored version" has no time limit and also covers a device that answered
  a login: such a device can already open the record (it is eligible for the owner's `CK`), so trusting its write adds
  nothing (the reasoning of ADR-090 §3); the hub cannot tell kinds apart (the body is sealed).
- Sessions on other devices get the renewed token through the `credentials` hint of the new version; the 1800 s
  margin covers a lost hint (the reconcile step re-reads every owner's records) and the provisioning.
  A measuring
  device that is an older runner does not renew: roll the runners out before the first full login.
- A crash while a login runs leaves `tmp/login-<id>/config/.credentials.json` until the daemon removes stale login
  directories at its next start (as for every login, 05-runner §11.2).
- The keychain stays untouched only while the pinned program reaches it through `security` in `PATH`; a new pin is
  checked for this by the upgrade gate (`runbooks/claude-code-upgrade-gate.md`) like the screen labels.
- Roll-out: hub first (accepts the renewal write), then runners (new settings have defaults), then the agent tool.

## Alternatives considered
- Renewal by the program (`claude` with a written `.credentials.json`): no command renews without a session start;
  starting a session costs model use.
- Refresh token only in the runner's store: the subscription would be lost with the device and could not move.
- Keeping setup tokens: the overview would stay empty (403).

## Deviation from DESIGN.md
None beyond [ADR-090](090-every-subscription-logged-in-centrally.md).
