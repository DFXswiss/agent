# ADR-081: Model access with fallback, visible quotas and DFX access on own hardware

Status: Accepted (2026-11-24, after a review of the draft with fresh context).
Amends ADR-010 (selection), ADR-052 §4, §6 and Consequences (operator subscriptions:
exhaustion moves running sessions, blocks survive a restart, the operator's subscriptions are polled), ADR-062 §1 and
§3 (case "own hardware + DFX access" is reachable and is booked from the provider's figures) and ADR-076 §1 (two new
attention reasons). §8 added 2026-11-30 (HOT-39): no own subscription of an account that is already an organization's
subscription.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §7: the DFX key issuer and its management key are central.
Amended by [ADR-791](791-one-model-and-provider-family-per-session.md) (2026-12-08): §3 and §4 move a session only
inside the provider family it is bound to.
Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) (2026-12-08, rule E-73): §2 to §5 - the hub keeps the limits, walks the order, chooses the subscription with the most free quota and decides moves, pauses and waits; the runner reports facts and carries the hub's order out.
The cost classes and the crossing rule of §1 stay.
Amended by [ADR-538](538-a-runner-is-only-hardware.md) section 5a (2026-12-27, pull request #3401): §2, §3 and §6 - a token file is no subscription any more; the operator pool consists of further subscriptions with `use: pool`, and what the text below says of files is history.

- [KONZEPT](../KONZEPT.md): [§4 Punkt 4](../KONZEPT.md#k-4-b4), [§6 Punkt 2](../KONZEPT.md#k-6-b2), [Idee 45](../KONZEPT.md#k-idee-45), [Idee 46](../KONZEPT.md#k-idee-46), [E-02](../KONZEPT.md#e-02), [E-04](../KONZEPT.md#e-04), [E-05](../KONZEPT.md#e-05), [E-07](../KONZEPT.md#e-07), [E-11](../KONZEPT.md#e-11), [E-19](../KONZEPT.md#e-19), [A4](../KONZEPT.md#a-4)
- Deviates from DESIGN.md: no
- Summary: Model access with fallback, visible quotas and DFX access on own hardware: a used-up subscription is passed over within its cost class (never silently from own to paid DFX access:
  a setting or the card `quota_choice`), exhaustion confirmed by the provider and kept across restarts, waits that name their time and continue by themselves, quotas of own and operator subscriptions per organization, a limited provider key per org device booked from the provider's figures

## Context
- Rule [E-02](../KONZEPT.md#e-02): the platform grows with devices **and model accesses** and reports clearly when
  capacity is reached instead of failing. [§6 Punkt 2](../KONZEPT.md#k-6-b2) names "Claude-Abonnements und verfügbare
  Kontingente, soweit technisch auslesbar" among the things to synchronise. [§4 Punkt 4](../KONZEPT.md#k-4-b4): without
  own credentials the system uses DFX model access through OpenRouter.
  [Idee 46](../KONZEPT.md#k-idee-46-b3): own
  hardware + DFX model access is charged as tokens; [Idee 45](../KONZEPT.md#k-idee-45): fully own resources are free.
  [E-07](../KONZEPT.md#e-07): the operator's subscriptions for approved organizations; [A4](../KONZEPT.md#a-4): amounts
  are plaintext at the hub.
  [E-05](../KONZEPT.md#e-05): a missing precondition is started, not explained;
  [E-04](../KONZEPT.md#e-04): everything works without a browser; [E-11](../KONZEPT.md#e-11): no approval as a
  precondition; [E-19](../KONZEPT.md#e-19): whole classes of defects are excluded.
- Built state: an operator subscription that answers `401`/`403` is blocked in memory until its file changes, a `429`
  defers it for new sessions for 300 s (ADR-052 §6); a restart forgets both.
  A running session stays on an exhausted
  subscription and its turns end with the provider's limit error; nobody is told; there is no move to another
  access.
  The quota of a user's own subscription is polled (05 §10.6) and shown to that user; a long-lived token reads
  as "not readable" (KOR-40); the operator's subscriptions are never polled.
  DFX model access exists only on platform
  devices (ADR-062 §1: "defined by the rule but cannot occur yet").

## Decision

### 1. Cost classes and the one rule about crossing them
- Every model access belongs to one **cost class**: `own` – the user's own subscription (`subscription`) or own API key
  (`api_key`), paid by the user outside the platform; `dfx` – an operator subscription (ADR-538) or DFX model access
  through OpenRouter (`platform`, also the per-device key of §7), both charged by ADR-062.
- An owner **belongs to `own`** for a session when a step of the preference names an own credential and the owner
  has such a record (cached on the device, or the hub answers anything but "missing" when it is fetched).
  An owner
  without any own credential uses DFX access as before ([§4 Punkt 4](../KONZEPT.md#k-4-b4)).
- **Inside a class the platform falls back by itself, deterministically** (§3).
  **From `own` to `dfx` it never falls
  back silently** – neither because the own subscription is used up nor because the own credential cannot be used on
  this device right now (no `CK` yet, the hub cannot be reached, a malformed record): only when the session's owner
  switched on "use DFX access when my own access is used up" (`fallback.own_to_dfx`, default **off**) or a person
  allowed it for this task (§5, the card).
  This also holds for the explicit `subscription` preference: the operator
  pool after the owner's own subscription is a `dfx` step.
  The rule "no silent fallback for an explicit preference" of
  `model.access` stays: an explicit `api_key` or `platform` preference has no fallback at all.
  Exception (ADR-320,
  change of 2026-12-04, the owner's decision "nichts privates Abo"): the user's hosted orchestrator never uses the own
  class - its main session takes only the operator pool of an organization of its owner (`agent_runner.model.hosted`),
  so the crossing rule does not apply to it.
- Inside `dfx` the move from the operator's subscriptions to `platform` follows `fallback.operator_to_platform`
  (default **on**).
  Both settings belong to the user (`PUT /v1/me/settings`), are delivered with every session of the
  owner in the device state (`fallback`), and an older hub that does not deliver them means the defaults.

### 2. Exhaustion: detected, confirmed by the provider where possible, kept across restarts
(Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6, 2026-12-08: the runner reports each
refusal as a fact; the hub keeps the limits in `hub.access_limit` and applies the rules of this section with the same
values.
The read of the usage endpoint at once after a `429` stays on the runner as measurement, with the limits of
this section - at most once per access per `CHECK_S`, the wait the endpoint demands after its own `429`, repeated
until answered or 900 s passed: the device that measures the access brings its next poll forward and sends the
reading with the items of the polls (`quota`; until 2026-12-27 also `operator_quota`); it marks nothing and decides nothing - the hub acts
on the reading it is sent.)
(Amended 2026-12-14 by the guest change OWN-REFUSAL, `contracts/changes/OWN-REFUSAL.md`: a request the gateway answered itself - its turn gate's `403`, its budget's `429`, marked `gateway_refusal` - is no refusal of the provider; the runner reports it as no fact and brings no read forward for it.)

- Only subscription accesses are exhausted in this sense (an API key or OpenRouter answers `429` for a short rate
  limit; the platform budget and the credit have their own rules, ADR-026/ADR-062).
  An **access key** names one
  subscription: `own:<owner_id>` or `operator:<entry>`, the entry `sub-<record ID>` (until 2026-12-27 also a file name).
- **Trigger**: a gateway `usage` record with status `429` of a session on such an access.
  **Confirmation**:
  - *readable quota* – the runner reads the usage endpoint with the same token at once (at most once per access per
    `CHECK_S` = 60 s): the access is exhausted when one of the windows of the whole subscription (`five_hour`,
    `seven_day`; a per-model `weekly:<model>` window does not count – Claude Code changes the model itself –, except
    for a session on a required model: there the week of its model family counts too, [ADR-641](641-choose-the-model-of-every-task.md) §6) reports
    `used_percent >= 100` with `resets_at` in the future; it is exhausted **until the latest `resets_at` of those full
    windows** (the provider's own release time).
    A read the endpoint does not answer (another status – its own `429`
    too –, a malformed document, a transport error) is repeated by the step `model_fallback` until it is answered or
    `PROBE_S` passed since the first unanswered read; every read of the access keeps the wait the endpoint demands –
    after its own `429` `max(Retry-After, 300 s)`, the rule of the quota polls (05 §10.6), else `CHECK_S` (added
    2026-11-30: Claude Code ends its turn after one refused request, so the next `429` – and with it the next read –
    could otherwise only come with the next prompt; the session kept getting the provider's limit error although its
    subscription was used up).
  - *streak* – otherwise (the quota is not readable, KOR-40, or it reads below 100 % because the figures lag): the
    access is exhausted after `STREAK` = 3 `429` records of it within `STREAK_S` = 300 s without a successful record
    in between, until `now + PROBE_S` (900 s); when the time is up the access is tried again (the next start or resume
    uses it), and a further streak marks it again.
    A single `429` marks nothing (Claude Code retries it).
  - The quota polls (own subscriptions every 900 s, 05 §10.6; operator subscriptions every 900 s, §6) mark an access
    exhausted, or release it, with the same rule, also without any `429`.
- **Kept across restarts**: runner table `runner.access_limit` (access key, `until`, `readable`, `limited_at`); read at
  start, a row whose `until` passed is released.
  The ADR-052 `401`/`403` block of an operator file is kept there too
  (with the file's identity: a new file content releases it).
- **Untrusted guest**: a readable quota is decided by the provider, not by the record; a streak on an own
  subscription can only hold that owner's sessions; a streak on an operator file counts against the ADR-052 §6 limit
  of the session that completed it (one block, deferral or mark per session per 10 min), so one guest cannot take
  the pool.
- **Shared limit of the per-device DFX key** (§7): a `402` of an org device's `platform` session (the key's `limit`
  is reached before the issuer raised it) marks `dfxkey:<device_id>` until `now + 120 s` (two issuer polls).
  While the
  issuer's room of the day is used up (§7) the limit is not raised until 00:00 UTC, so each further `402` marks it
  again until then.

### 3. Order: the next available access of the same cost class
(Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §2 to §4, 2026-12-08: the hub walks this
order, unchanged.
Within the operator pool the estimated load of a device is replaced: the entry with the highest
free figure of "My subscriptions" wins, less `START_SHARE` = 10 points for each session the hub placed on it since
its reading, on any device; `LIVE_SHARE` is dropped, and an entry without a reading ranks last.
Amended again by ADR-818 §6, 2026-12-16: the highest product of the share left of the 5-hour window and of the week
wins, unrounded, across the owner's own subscription and the organization's further subscriptions (until 2026-12-27 also the operator's token files);
the sessions placed since a reading only break a tie.
Amended again by ADR-818, 2026-12-21: a window a readable reading does not report counts as whole.
Amended again by ADR-818 §4 and §6, 2026-12-31: the product is divided by one plus the sessions placed there that the reading does not show yet, and one with less than 10 % left of either window comes last.)

`model.access.resolve` walks the steps of the preference as before (`auto`: own subscription → own API key → operator
pool → `platform`; ADR-052 §4) and now **skips exhausted accesses**:
- operator pool: the usable files that are not exhausted, chosen by **estimated load** (lowest first), then as before
  (fewest bound sessions, unused longest, name).
  The estimated load of a file is the `used_percent` of its fullest
  window of the last reading plus `START_SHARE` = 10 points for each session bound to it since that reading and
  `LIVE_SHARE` = 2 points for each other session bound to it (a binding the daemon read from its store counts as
  older than every reading):
  - *a file without a reading* (its usage endpoint refused the token, or the reading had no window of the whole
    subscription) is on the same scale, not in a tier of its own: it starts from the mean `used_percent` of the
    usable files with a reading (0 when none has one), and every session bound to it in this daemon counts
    `START_SHARE` (no figure will ever contain it).
    So it takes its share of a burst like every other file instead
    of being kept as a last resort while the estimates of the measured files climb past 100;
  - *why*: a file's quota is read only from time to time (the poll of §6, a check after a `429`; observed: about
    hourly), while starts come in bursts.
    Ordering by the reading alone gave every start until the next reading the
    same file: on 30.11. eleven starts within minutes all went to the file with 98 % free, its five-hour window was
    full after about 90 minutes and the sessions got `429`; after the next reading the same happened to the next file
    (15 % → 54 % in one hour).
    A binding the figure does not contain yet now counts at once, so a burst fills the files like water levels:
    eleven starts on files with 98, 76, 60, 51 and 48 % free (no session bound yet) are bound 5, 3, 2, 1 and 0
    times instead of 11, 0, 0, 0 and 0;
  - *the shares*: eleven sessions drew about 96 points in 90 minutes (about 9 each), another window rose 39 points in
    one hour, so one new session is expected to draw about 10 points before the next reading.
    A session that was
    bound before the reading has its start (context, first plan - the expensive part) in the figure already; its
    further draw until the next reading is counted with 2 points;
  - *no cap*: the estimate only orders the files; it never excludes one.
    A file is excluded only by the rules above
    (exhausted - a full five-hour or seven-day window counts as 0 % free and takes no new binding -, blocked,
    deferred, refusing the model, not allowed for the organization), so when only one file has room every start goes
    there.
    A new reading replaces the estimate by the provider's figure;
- a step after an exhausted `own` access is a `dfx` step only when `fallback.own_to_dfx` or the task's consent allows
  it; `platform` after an exhausted operator pool only with `fallback.operator_to_platform`;
- the result depends only on the stored limits, the latest quota snapshots, the bindings and the settings (no
  randomness).

When no allowed access is left the result is **wait**: `until` = the earliest release among the skipped accesses
(an own credential that cannot be used right now: `now + RECHECK_S`, 300 s), and `choice` = a `dfx` access would be
available but the crossing rule bars it (never while the organization's credit is exhausted).
Without any release time
(only blocked `401`/`403` files and no allowed step) the start fails with `model_access_unavailable` as before (the
reconnect step of ADR-079 applies).
A **new main session** then starts on the skipped access with the earliest release
(so its VM, its gateway and its Claude Code are ready; an own credential that does not open: no start, the task waits)
and is paused before its first prompt (§4).
A **new subagent session** fails at once with `model_quota_exhausted`.

### 4. Running sessions: move, pause, continue by itself
(Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6, 2026-12-08: the hub decides each of
the points below and sends the runner a new access order; the runner executes it - in place, by interrupt, suspend and
resume, or by a pause with the hub's wait.)

Amended by [ADR-791](791-one-model-and-provider-family-per-session.md) (2026-12-08): a session is bound to the
provider family of its first access (`claude`: the owner's subscription and API key, the operator's pool; `openrouter`:
DFX access over OpenRouter) and to its model for its whole lifetime.
The moves, waits and resumes below happen only
inside that family: the example of point 2 (operator subscription → DFX access) and every other move between the
families no longer happens; such a session waits for an access of its family (point 3), and the next resume of point 5
returns only to an access of its family.
A session served across families ends with `model_not_allowed`.

Reconcile step `model_fallback` (after `billing`, on every desired state and every 5 s by the task of the same name):
1. **Same kind** – a session on an exhausted operator file whose pool has another selectable file is rebound in place
   (the gateway renewal of ADR-052 §5; no restart, the model stays).
   ADR-052 §6 is amended: a *confirmed exhaustion*
   moves running sessions; a short `429` still does not.
2. **Other kind** (a model change, e.g. operator subscription → DFX access over OpenRouter): Claude Code needs another
   model environment, so the session is paused like a credit pause (ADR-062 §6: interrupt, suspend under the
   deliverer's lock, recorded first in `runner.model_pause`) and resumed at once; the resume resolves the access anew
   (§3) and the session receives one fixed sentence as its continuation prompt (§5).
3. **Nothing allowed** – the session is suspended with the reason `model_quota_exhausted`, `wait_until` and
   `dfx_choice` (§3) in its transition; a prompt that arrives meanwhile stays pending (as for credit).
   (Amended by [ADR-1148](1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md), 2026-12-14:) the same wait also holds a main session while its access is usable, when the urgency rule holds it on the organization's subscriptions; it ends when the hub releases the hold.
   The pause ends by
   itself when its `until` is reached, when an access becomes available earlier (a quota poll releases it, a file is
   renewed) or when the owner's setting or the task's consent allows a `dfx` access; the session is resumed and gets
   the continuation sentence; a session that was idle stays suspended until its next prompt, which is then delivered.
   (Amended 2026-12-08, FIX-02 later change:) a session that is idle because the provider's rate limit ended its turn
   counts as interrupted and gets the continuation sentence too - its work was not done.
4. A **subagent session** is moved in place (point 1) but never paused.
   (Amended 2026-12-08, FIX-02 later change; it
   ended with `model_quota_exhausted` before:) with no allowed access of its kind its turn ends on the provider's
   refusal and the platform continues it once the access is free again - at its release, or earlier when it is
   released earlier or another file of its kind can be used (`model.retry`) -, so the parent's instruction goes on
   instead of failing.
5. **No flapping**: a running session is never moved back.
   When its former access is released, the next resume or
   start resolves anew and may return to it (one more switch sentence).
   An access is marked again only by a new
   confirmation (§2).
6. **Credit first**: a session paused for credit (ADR-062 §6) and for model quota keeps both records; it is resumed
   only when neither holds, and its wait shows the credit reason first.
7. **Refused access** (HOT-26, ADR-092 §5): a main session whose subscription access the provider refused (`401`, a
   renewal revoked the former token) holds its prompts; after its turn ended it is continued by itself on the renewed
   access of the same subscription or on another usable file of the pool (point 1), with the renewal sentence (§5).
   At most 3 tries without a successful answer, at most 300 s without a valid access; then the error stays visible.
   (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6, 2026-12-14: the refusal of a further subscription names the record version the session's gateway held, and the hub blocks nothing for a version a later write replaced, so such a session stays on the renewed record.)
8. **Model not in the plan** (HOT-26, the same flow): a subscription may refuse the session's model although its quota
   has room ("Usage credits are required for this model", `429`).
   The gateway journals such an answer with `refusal:
   model_not_in_plan`; it is neither a deferral nor an exhaustion (§2).
   The runner remembers the refusal for that
   access, that model and that content (6 h, memory; a new login or plan of the file ends it) and the pool's choice
   leaves the access out for that model from then on (§3, also for new sessions).
   The session holds its prompts; once
   its turn ended it moves to another file of the pool that is not known to refuse the model (the one with the most
   room first) and gets a sentence.
   Without one it **keeps its model** – it never falls back to another model for
   this – and waits with the task line "no subscription with access to <model> free" (audit cause
   `model_unavailable`, once per wait) until a file that serves the model is usable or the refusal's time passed.
   An
   own subscription that refuses the model waits the same way (the crossing rule of §1 is not lifted for it).
9. **Removed own access** (added 2026-11-30): when the owner's own record (subscription or API key) is deleted while a
   main session runs on it (`working`, `idle`), its gateway's credential is withdrawn as before (05 §2.6), but the
   session does not fail with `model_access_unavailable` when another access is allowed now: without an own credential
   the owner no longer belongs to `own` (§1), so the operator pool and `platform` need no crossing rule.
   It is moved
   like point 2 (a `switch` pause without `until`), and an interrupted turn gets the removal sentence (§5); the audit
   `session.model_switched` names the cause `unusable`.
   Without another access, for a subagent and for a session that
   is still starting it fails as before.

### 5. The human and the session are told
(Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6 and §8, 2026-12-08: the hub writes
`session.model_switched` and the wait; the runner renders the sentences below from the fields of the hub's order; the
session also shows why it runs on its subscription.)

- **Session**: one sentence as the continuation prompt, `"The platform switched this session's model access from
  <from> to <to> because <from> is used up until <time>. Continue the interrupted work."` or, without a change,
  `"The model quota is available again. Continue the interrupted work."` (no user text; stable prompt ID per pause);
  after a removed own access (§4 point 9) `"The platform switched this session's model access from <from> to <to>
  because <from> was removed. Continue the interrupted work."`;
  after a refused access (§4 point 7) `"The platform renewed this session's model access; the last request was
  refused with the former access. Continue the interrupted work."`.
- **Refused access**: the continuation writes `session.model_switched` with the cause `renewed` (towards a hub with
  `model_fallback.api >= 2`); the task view shows the quiet line "Zugang erneuert – weiter (…)", without a
  notification.
  A session that waits for a subscription with its model (§4 point 8) writes the cause
  `model_unavailable`: "Wartet: kein Abo mit Zugang zu <Modell> frei" (with the owner's notification); its move to a
  file that serves the model gets `"The platform moved this session to a subscription that serves <model>; the last
  request was refused because the former subscription does not cover <model>. Continue the interrupted work."`.
- **Human**: every switch writes the audit row `session.model_switched` (from/to access and model, cause, until;
  metadata only) and an in-app notification to the task's owner ("Modell gewechselt: … → …"); the task view shows the
  line, from the newest such row the hub serves with the task (`model_switch` of `GET /v1/tasks/{task}`; change note
  of 2026-12-04, contracts/changes/TASK-SESSION-FACTS.md).
  A wait is the attention record of the task (ADR-076): `blocked/quota_wait` "Wartet auf Modellkontingent –
  weiter um 14:05" when no person is needed (counted under "No agent", never "Running": no agent works while it
  waits; `working/quota_wait` before 2026-12-01), `needs_decision/quota_choice` "Dein Abo ist bis 14:05 erschöpft – mit
  DFX-Zugang weiterarbeiten?" when `dfx_choice` is set.
  The card offers "Mit DFX-Zugang weiterarbeiten" (`POST
  /v1/tasks/{task_id}/model-consent`, task writers; sets the task's consent, delivered as `model_consent` with the
  task's sessions; audited `task.model_consent`; CLI `agent-platform task model-consent --task ID`) and, to the
  session's owner only, "Immer so" (the setting of §1; CLI `agent-platform settings set --fallback on`).
  Without an
  answer the task continues by itself at the release time on the own subscription.

### 6. Quotas visible, as far as readable
- **Own subscriptions**: as before (05 §10.6, `GET /v1/me/quotas`), plus the latest observed limit: the `quota` outbox
  item may carry `limited: {at, until, readable}` (`runner.access_limit`), stored in `hub.quota_limit`.
- **Operator subscriptions**: further subscriptions with `use: pool`, measured per record like every further subscription (ADR-538 §5a).
  Until 2026-12-27 the runner of a platform device polled every token file and sent the snapshot item `operator_quota`, which the hub kept per device (`hub.operator_quota`).
  The hub drops the item since then.
- `GET /v1/orgs/{org_id}/quotas` (members of the org): the caller's own subscription, whether the organization may use
  the operator's pool (`operator.granted`, verified platform log, ADR-079; the list beside it is always empty since 2026-12-27) and whether DFX access over OpenRouter is available.
  Corrected 2026-12-28 (pull request #3664): this text called `operator.granted` the release of the operator's subscriptions; it is the permission alone and says nothing of a released subscription.
  "Not readable" is shown honestly with the last observed limit time.
  The web shows it in the organization settings
  ("Modellzugang und Kontingente"); the CLI has `agent-platform quotas --org ORG` (E-04, `agent-parity.md`).
  Corrected 2026-12-01 ([ADR-091](091-subscriptions-at-a-glance.md) §3b): the answer carried a summary (`usable`,
  `exhausted`, `next_release`) over the own subscription and the token files, shown as the counter "Subscriptions: n
  available · m used up" of the situation view; it never counted the further subscriptions the pool uses and
  contradicted the provider line of "My subscriptions" right below it.
  Summary and counter are removed; the one count
  is that provider line.
- One rule per subscription (`agent_hub.models.quotas`, corrected 2026-11-26 with ADR-091 §3): its **binding window** is
  the window of the whole subscription with the highest use – a window whose reset has passed counts 0, the week on a
  tie (an operator subscription's `used_percent`/`resets_at` are those of it); it is **exhausted** by the rule of §2
  (until the latest reset of its full windows, or by its latest limit).
  `GET /v1/me/subscriptions` names the same state
  for every subscription record of the caller (`state {usable, binding, release}`), always over the windows its
  reading shows (for the own subscription with its latest limit; which windows stand after the reports of several devices is one rule for every subscription, [02-data-model](../spec/02-data-model.md) `quota_unreadable`, 2026-12-29), so the page "My
  subscriptions" counts "usable now" and the next release by the rule of this summary (its card on the home page is
  gone since [ADR-642](642-every-view-in-one-place.md), 2026-12-04).
  Shares are shown as
  what is left (100 % less the used share; a window whose reset has passed is free again) in the settings sections and
  on that page alike.
- The runner sends the new fields and items only to a hub whose device state carries `model_fallback: {api: 1}`;
  the causes `renewed` and `model_unavailable` of `session.model_switched` (§4 points 7 and 8) only with `api: 2` or
  later (HOT-26).

### 7. DFX model access on own hardware (idea 46 case 3)
Two variants were weighed:

- Main key
  - (i) Limited key per org device, created by a platform device: stays on the platform device (only the management key can create keys; it never leaves)
  - (ii) Relay through a platform device: stays on the platform device
- Measuring
  - (i) Limited key per org device, created by a platform device: the provider's own figures per key (`GET /api/v1/keys/{hash}`: spent USD), exact for money
  - (ii) Relay through a platform device: exact per request
- Zero knowledge
  - (i) Limited key per org device, created by a platform device: prompts go from the org device straight to the provider; no DFX machine and not the hub sees them
  - (ii) Relay through a platform device: every prompt of the own hardware passes a DFX device in plaintext; the hub would have to carry the traffic (devices only talk to the hub) or a platform device would need a public endpoint – both break §5 point 2 or the network rules
- Cost risk
  - (i) Limited key per org device, created by a platform device: bounded per key by the provider (`limit`), updated every minute to the org's credit
  - (ii) Relay through a platform device: bounded by the relay
- Availability
  - (i) Limited key per org device, created by a platform device: own hardware works while DFX devices are down
  - (ii) Relay through a platform device: own hardware stops when the relay is down
- Cost
  - (i) Limited key per org device, created by a platform device: no traffic through DFX
  - (ii) Relay through a platform device: all model traffic through DFX

**Decision: variant (i).**
OpenRouter offers it reliably: keys created through `POST /api/v1/keys` with a management
key, each with a USD `limit`; the plaintext key is returned once; `GET`/`PATCH`/`DELETE /api/v1/keys/{hash}` read the
spend and change or remove the key.
(A management key of a personal account is refused by these routes – the
operator needs one of an organization account.)
- **Issuer**: a platform device whose runner has `AGENT_RUNNER_OPENROUTER_MANAGEMENT_KEY_FILE` (0600, platform devices
  only, never logged, never sent) announces itself with the item `dfx_key_state {issuer: true}`.
  The hub elects the
  online issuer with the smallest device ID.
  A key file on a device's disk: Contradicts [E-50](../KONZEPT.md#e-50) (everything stored centrally), open in [KONZEPT part D](../KONZEPT.md#d-offen).
- **Request**: only while billing is active (a price list in force, so the `platform` factor exists): for every
  active org device of an organization that is not exhausted, and without a key, the issuer's device state lists
  `dfx_keys.requests: [{request_id, org_id, device_id, device_kem}]` (`device_kem` from the hub's device registry).
  Before creating, the issuer deletes a key named for the same request that a crash left behind (lookup by name).
  It
  creates one key per org device (`name` = `dfx-` + the request ID – its first characters are the time part of a
  UUIDv7 and would not tell requests apart –, `limit` = `min(headroom_usd, AGENT_RUNNER_DFX_KEY_MAX_HEADROOM_USD)`, at
  most the issuer's room left of the day; a request without room, or while that room is used up, gets no key, see
  "Bounding the cost"), seals it with HPKE to `device_kem` (info binds request, org, device, `device_kem` and key reference),
  signs the envelope with its device signing key, forgets the key and sends `dfx_key_issued {request_id, org_id,
  device_id, key_ref, envelope}`.
  The hub stores the envelope (ciphertext only) in `hub.dfx_key` and delivers it in the
  org device's state (`dfx_key_held`).
- **Org device**: accepts the envelope only when its signer is a platform device certified in its verified platform log
  and the header names this device, its own KEM key and an organization it serves (a hub-made key could route prompts
  to someone else's provider account: refused).
  It keeps the envelope sealed in `runner.dfx_key` and opens it only for
  a provisioning.
  With such a key the strategy `platform` is available on the org device; the session's access is
  `platform`, its usage items carry the origin `platform`, and the hub does **not** charge them (an org device can
  neither cause nor avoid a charge, ADR-062 §1).
  Accepted risk: the plaintext key is in the guest's gateway and on the
  device owner's machine during a session (like any own credential); it is bounded by its `limit` and every cent is
  booked.
- **Measuring and booking**: the issuer reads the spend of every listed key (`dfx_keys.keys: [{key_ref, org_id,
  device_id, headroom_usd, disabled, revoke}]`) every 60 s and reports the provider's **cumulative** spend:
  `dfx_key_usage {key_ref, org_id, device_id, spent_micro_usd, at}`.
  The hub books the difference to the highest
  cumulative figure it has booked for that key (`hub.dfx_key.booked_micro_usd`; a lower or equal figure books
  nothing), so a repeated report, a new issuer after a failover or a crash never books twice or loses anything.
  The
  booking is a `tokens` charge: amount = provider cost × the price list's factor `platform` (the provider cost *is* the
  purchase price), split over the sessions of that device by the provider cost their own usage items reported since
  the last booking (largest remainder; a share without any reported session usage stays with the organization and the
  device), quantity `{source: "provider_key", key_ref, cost_micro_usd}`.
  A revoke reads and books the final spend
  before the key is deleted.
- **Bounding the cost**: on every poll the issuer sets `limit = spent + headroom_usd`.
  The hub divides the org's
  balance (divided by the `platform` factor) evenly over the org's keys, at most `AGENT_HUB_DFX_KEY_HEADROOM_USD`
  (default 5) each, so the sum of all keys' room never exceeds the credit; the issuer caps it once more at
  `AGENT_RUNNER_DFX_KEY_MAX_HEADROOM_USD` (default 5), so a compromised hub cannot raise a limit beyond that.
  Each
  issuer also keeps two bounds of its own: at most `AGENT_RUNNER_DFX_KEY_MAX_KEYS` (default
  1000) keys in total, those being revoked included until they are deleted, by the issuer or at the provider
  (further requests are refused), and at
  most `AGENT_RUNNER_DFX_KEY_MAX_USD_PER_DAY` (default 500) of room granted to all its keys together per UTC day (a new
  key's limit and every raise above the highest limit counted for the key count, a lowered key raised back counts
  nothing; the day's sum is kept in the runner's store across restarts, the highest limit of a key per daemon, so after
  a restart a raise counts above the key's limit at the provider; beyond it a request gets no key and limits stay where they are until the next day).
  An exhausted
  organization gets `disabled: true` (switched off at the provider); a device that leaves the organization or is
  removed gets `revoke: true` (the key is deleted, the hub drops the envelope).
- **Controlled stop on own hardware**: the credit pause of ADR-062 §6 now also acts on an org device for every
  session whose access is `platform` (a DFX key); sessions on own access there are never touched.
- **Operator subscriptions stay on platform devices** (open question F2; ADR-052 §2): no token of the operator's pool
  ever reaches an org device.

### 8. No own subscription of an organization's account (HOT-39, amended 2026-11-30)
An own subscription comes first in the order (§3).
When the Claude account behind it is already a subscription of one
of the owner's organizations (ADR-090 §3), the copy spends the same quota twice and before the organization's sessions
do: one local `claude sync` emptied the shared five-hour window in 30 minutes and the organization's sessions stood
still.
The hub never sees a token, so whoever holds one names its account:
- **Account reference**: the provider's profile endpoint (`GET …/api/oauth/profile`, the headers of the usage endpoint)
  names the account of an OAuth token; `account_ref` = hex SHA-256 of `claude-account:` and the lower-case account
  UUID.
  Two records of one account have the same reference; the reference reveals neither the account ID nor the
  address.
  `hub.subscription_account` keeps the newest naming per record (`upload` or `measured`; NULL when a write
  named none, so a late reading of a replaced token cannot name the old account again).
  Amended 2026-12-18 (ADR-818 §6 amendment 2026-12-17): an upload's naming carries the hub's time of its write, and a
  measurement that names the same account leaves it as it is; one that names another account replaces it as before.
  An upload replaces the stored naming of its record also when that naming's `seen_at` is ahead of the hub's time, so
  for an upload the newest naming above does not win.
- **Duplicate**: an own subscription (the primary record) whose account is named by a further subscription record whose
  mirrored use lists an organization the owner is an active member of (amended by
  [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md): and the further record's owner as well - the one
  rule of list and placement; a record that rule does not release never serves the owner's sessions, so it makes
  nothing a duplicate).
  The operator's pool (`pool`) does not count.
  Amended 2026-12-28, for both agent programs: the further record's naming counts only while it belongs to the record's current version (`seen_at` not before the version's time, or the first version).
  A logged-out record keeps its use and its account's name and is measured no more, and the hub does not see the logout in the sealed record, so it had refused every own login of that account for good.
  A device's renewal, a move between a person and an organization and a rotation of the key keep the login and carry the naming on.
  After any other write (a rename, a new login) the record counts again with the next measurement of its new version.
  Until then an own login of the account is stored, and one stored before loses its mark as a duplicate and serves its owner's sessions; both are recognised with that measurement.
  A reading names the very record it read (`quota.read_copy`, [ADR-1892](1892-subscriptions-owned-by-an-organization.md) section 6d), and the hub names the account only while the stored record is that copy, whatever the device's clock says: neither a late reading of the former token nor a clock that is ahead names a logged-out record or a login stored after a removal.
  The device measures a new version at once, normally within a minute.
  A reading of an older runner names no copy: for a record that can be an organization's subscription - every one but a person's primary one, of either program - it counts from one minute after the write of a later version on, normally within 15 minutes.
  For the first version, and for a person's primary record, it counts at once.
- **Refused at upload**: `PUT /v1/me/credentials/claude_subscription` takes the optional `account_ref`; for a duplicate
  the hub answers `409 subscription_duplicate_account` and stores nothing.
  The agent tool reads the profile before every
  write (`claude connect`, `sync`, `watch`, `setup-token`); a token the endpoint refuses (`401`/`403`, every setup token)
  is stored without a reference, any other failure stores nothing (`claude_account_unreadable`).
  `claude watch` reports a refusal once and
  then sends neither that token nor that account again until Claude Code is signed in with another account - no
  error loop, also under the service's restart policy.
  Since 2026-12-28 it asks the hub again about once an hour, because the organization may have logged its subscription out, and reports the same account no second time; `claude service install` syncs once first and installs nothing
  for such an account.
- **Recognised at the next measurement**: the measuring device reads the profile once per record version after a
  successful reading (`quota.account_ref`, towards a hub with `subscriptions.api >= 3`), for the primary and every
  further subscription.
  A copy of a token with the profile scope (a Claude Code login token) stored before this rule,
  by an older tool or by a client that sends no reference is thereby recognised within one poll interval (900 s).
- **Residual risk: setup tokens**: a setup token carries only the inference scope; the profile endpoint and the usage
  endpoint both refuse it (`401`/`403`, 05-runner.md §10.6), so its account is never named.
  A copy made by `agent-platform
  claude setup-token`, or by a device `claude.login` without `subscription_id` (it stores `kind: "setup_token"` through
  `PUT /v1/device/credentials/{owner}/claude_subscription`), is therefore neither refused nor recognised, marked or
  skipped.
  No clean way names the account before such a token is stored: the program prints only the token, and a
  second token of the same computer (the Claude Code login) need not belong to the same account.
  Accepted: the guide
  tells agents not to make a setup token of an organization's account; the owner removes such a copy.
- **Skipped and marked**: the device state lists such owners in `subscriptions.duplicates`; `model.access` treats their
  own subscription as missing, so their sessions take the organization's subscription from the pool (§1: the owner
  then belongs to `own` only through an own API key).
  Amended 2026-12-29, for both agent programs: it is missing only on a device that opens the organization's subscription of the account (`agent_hub.subscriptions.opening`).
  The device holds the credential key of that record's owner, its runner announced the feature the record needs, and the hub verifies the record.
  The record also serves the organization of the session: that organization itself or, for an admin's private organization, one it is served for on that device (`model.admin_private`, [ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md)).
  On every other device the own login serves as before, since skipped there it would leave its owner's session without any access.
  The model picker and the reviewer's request, which ask for no single device, treat it as missing only when every device of the organization that opens it opens the other one as well.
  A running session stays on its access until its next start or
  resume (§4 point 5).
  `GET /v1/me/subscriptions` marks the record `duplicate: true`; `agent-platform subscriptions
  list` shows the mark (until 2026-12-29 with `remove` as its next step).
  Nothing is deleted by the platform: the owner removes the copy, and only when the organization's subscription opens on every device their sessions run on.
- An own subscription of an account that is no organization's subscription is stored and used as before.
- **Both programs** (amended 2026-12-27 by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md), section "Amendment of 2026-12-27: both programs alike for a person"): the rule holds for a subscription of the second program alike, compared only with records of its own kind.
  Its `account_ref` is made from the account ID and the address in the login, without a request.
  The device state's `duplicates` still names owners of the first program's records only.

## Consequences
- New runner tables `runner.access_limit`, `runner.model_pause`, `runner.dfx_key`; new hub
  tables `hub.quota_limit`, `hub.operator_quota`, `hub.dfx_key`, columns for the session wait, the task's consent and
  the user's fallback settings; outbox kinds `operator_quota`, `dfx_key_state`, `dfx_key_issued`, `dfx_key_usage`; all
  additive.
  An older runner keeps working against a newer hub (it sends none of it); a newer runner sends nothing new
  to an older hub.
- Release: hub first, then runners.
  For case 3 the operator creates a management key of the provider's organization
  account and places it on the issuing platform device; without it own hardware simply has no DFX access (as before).
- Guest unchanged: the runner learns the release time from the usage endpoint, not from the `429` headers (the guest
  journal carries the status only).
- Residual risk: a compromised hub could obtain a limited key by naming a key of its own as `device_kem` – money
  within each issuer's bounds (`AGENT_RUNNER_DFX_KEY_MAX_USD_PER_DAY`, `AGENT_RUNNER_DFX_KEY_MAX_KEYS`), booked and
  visible, never content (the issuer does not hold the org log to check the KEM key against the device's enrolment).
- Each device learns an exhaustion itself (one provider check at its first `429`); the limits are not shared through
  the hub.
- §8: hub migration 0047 (`hub.subscription_account`), the error `subscription_duplicate_account`, the request field
  `account_ref`, the outbox field `quota.account_ref`, `subscriptions.api: 3` with `duplicates`, `duplicate` in the
  list; all additive (an older runner sends no reference, an older tool none either - then only the measurement finds
  a copy of a login token; a setup-token copy stays unfound, see above).
  One more provider request per record version on the measuring device and per tool write.
  Residual risk:
  the reference is chosen by its sender; a user can only hide or claim the account of their own record, and the
  measurement of the device, which holds the token, names it again.

## Alternatives considered
Moving rate-limited sessions on every `429` (drains every window in turn, ADR-052 §6); a fixed waiting time after a
`429` (the provider names the release); silent fallback from own to DFX access (contradicts §1 and costs the user money
without consent); one key per organization shared by its devices (every device would hold the same key and a removed
device could keep spending); the relay of §7 (ii).
