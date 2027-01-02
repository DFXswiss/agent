# ADR-818: The hub chooses the subscription of a session – a runner device only carries the choice out

Status: Accepted (2026-12-08; rule E-73 of the owner).
Amends ADR-052 §4 and §6, ADR-081 §2 to §5, ADR-090 §3,
ADR-091 §3b, ADR-092 §5, ADR-538 §3, ADR-641 §2 and §6, ADR-703 §1, ADR-775 §3 and ADR-788 §1, §3, §4 and §5;
section 12 lists each part.
Built in the six steps of section 14, all of them built.
Amended by [ADR-1032](1032-a-personal-model-for-subagents.md) (2026-12-11): section 5 - the model of `child_model` is
the request's, else the task owner's setting for subagents, else the task's, else the owner's default.
Amended by [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) (owner decision 12.12.2026): §2 - the
access order of the provider families `openai` and `google` is the route `relay` only.
Amended by [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) (owner decision 14.12.2026, section "Amendment (2026-12-14, pull request #1069)"): §2 - the relay-only order holds for `google` alone; a session of `openai` walks the one own step of its pinned kind over the owner's record under `CK`, like the first program's own step.
Amended by the guest change OWN-REFUSAL (`contracts/changes/OWN-REFUSAL.md`, 2026-12-14): §6, §10, decision h of §13 and step 5 of §14 - a `usage` record the gateway answered itself (`gateway_refusal`: its turn gate's `403`, its budget's `429`) is no answer of the provider, so it becomes no `access_observation` and brings no quota read forward.
Amended by [ADR-538](538-a-runner-is-only-hardware.md) section 5a (2026-12-27, pull request #3401): §1, §3, §4, §5, §6 and §10 - a token file is no access any more: it is no candidate, the hub gives no order with the source `file`, and a runner refuses one of an older hub as `missing`.
What the text below says of token files, of `hub.operator_quota` and of the item `operator_quota` describes the time before.

- [KONZEPT](../KONZEPT.md): [E-73](../KONZEPT.md#e-73), [E-62](../KONZEPT.md#e-62), [E-50](../KONZEPT.md#e-50), [E-31](../KONZEPT.md#e-31), [E-30](../KONZEPT.md#e-30), [E-58](../KONZEPT.md#e-58), [E-66](../KONZEPT.md#e-66), [E-61](../KONZEPT.md#e-61), [§5](../KONZEPT.md#k-5)
- Deviates from DESIGN.md: no
- Summary: The hub decides for every session which model access it runs on - the kind and, within the organization's subscriptions, which one - at its start and whenever the access of a live session must change, also while it is suspended, so a resume and a continuation carry out the order that is current then;
  a runner device contains no choice, ranking, estimate or fallback order and only carries the hub's order out.
  Which subscription wins among those a session may use is defined only in [KONZEPT E-73](../KONZEPT.md#e-73).
  The order between the kinds (own subscription, own API key, the organization's subscriptions, DFX access) does not change otherwise.
  The hub decides on metadata only and opens no credential; the runner opens the ordered records and, only to check their sealed use while a gateway may hold their token, the records its live sessions are bound to or hold as their installed holder (`held_holder`; a binding alone proves no delivery) - no other listed record - and uses an ordered record only after its own check of the sealed use.
  Every decision is logged centrally with all candidates and shown on the session.

The owner, 2026-12-08: „es kann nicht sein, dass ein Gerät selber entscheidet, welches Abo es benutzt.
Das ist alles
Hub-Arbeit, nicht Gerätearbeit.
Die ganze Logik gehört in den Hub, sicher nicht auf das lokale Gerät. […] Die
einzelnen Geräte sind eigentlich nur Runner, die sollten überhaupt keine Logik beinhalten, außer das zu tun, was der
Hub ihnen vorgibt.“
(Numbered after its pull request, `adr/README.md`.)

## Context

- The owner asked whether a new session always takes the subscription with the most free quota.
  It does not.
  The
  choice is made on each runner device: `Pool.choose` in `src/agent_runner/model/operator.py` takes, among the entries
  the device holds, the one with the lowest **estimated load** - the `used_percent` of its fullest window of the last
  reading the device has, plus `START_SHARE` = 10 points for each session **this daemon** bound to it since that
  reading and `LIVE_SHARE` = 2 points for each other session bound to it (ADR-081 §3).
  A second device knows nothing
  of the first one's bindings, so two devices fill the same subscription at the same time; the figure a device ranks
  by is not the figure people see; and which subscription a session got is visible only in that device's log.
- The whole decision around it lives on the device as well: the walk over the access kinds
  (`agent_runner.model.access.plan`, `_steps`, `walk`, `selection.order`), the crossing rules and their settings
  (`model.policy`), the marks of used-up, blocked and deferred accesses (`model.limits`, `model.exhaustion`,
  `Pool.observe`, table `runner.access_limit`), the moves, pauses and waits of running sessions (`model.fallback`,
  `model.gateways.operator_target` and `_moved`), the refusals (`model.revocation`) and the pool organization of the
  hosted orchestrator (`model.hosted.pool_org_of`).
- The hub already holds every input of the choice as metadata: which further subscriptions are released for an
  organization (`agent_hub.subscriptions.shared.released_in`, ADR-788), which device may open which owner's records
  (`store.shared_for`), the newest reading of every subscription (`hub.subscription_quota`), the state of a subscription for a model (`agent_hub.models.quotas.subscription_state`) and
  the one figure per subscription people see (`agent_hub.subscriptions.summary.account_free`, ADR-091 §3e).
  The model
  picker (`agent_hub.models.choice`) already repeats the runner's order and crossing rules by hand (`PREFERRED`,
  `_crossing`) to predict what the runner will do.
- The hub application is blind by design ([ADR-003](003-zero-knowledge-hub.md), [§5](../KONZEPT.md#k-5)), and the
  runner trusts only the sealed use of a subscription ([ADR-090](090-every-subscription-logged-in-centrally.md) §3).
  Neither changes.
  (Rule E-83 of 2026-12-14 lets the hub read the pull requests of the core repositories itself, [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md); it changes nothing for subscriptions.)

## Decision

### 1. Who decides

The hub decides, for every session, which model access it runs on: the **kind** (the owner's own subscription, the
owner's own API key, a subscription of the organization, DFX platform access) and, within the organization's
subscriptions - the further subscriptions released by ADR-788, those of the operator's pool among them -, **which one**.
It
decides

- at the start of a main session, in the transaction that places it (`agent_hub.sessions.lifecycle.place`),
- at the start of a child session, in the transaction that creates it (`agent_hub.operations.children.create_child`),
  and
- whenever the access of a live session must change (section 6) - of a running session and of a suspended one
  alike: every session that is not stopped or failed.

*Amended 2026-12-27 by #3318: the second point holds for a child on its parent's device.
For a child its registration places on another device the hub decides right after the answer, and for one that waits without a device in the transaction that places it (section 5).*

*Amended 2026-12-31 by #4724: the second point holds again for a child on any device, since a start waits behind no other work of the hub (section 5).*

**A resume and a continuation make no decision of their own.**
The runner provisions the order that is current when
the session resumes or continues (section 14, steps 3 to 5); the hub is not asked at that moment.
What keeps that
order the hub's current decision is the third point: the occasions of section 6 and the job `models.access_review`
(every 60 s) decide again for suspended sessions as for running ones, so the order a resume finds follows the facts
the hub holds - at once where an occasion reports the fact, within the job's period where only time passed.
Whether
the hub should decide again at the moment of a resume is open decision (i) of section 13.

The decision is one function, `decide`, of the new hub module `agent_hub/models/access.py`.
A runner device contains
no choice, no ranking, no estimate and no fallback order.
It carries out the order it gets (section 5) and reports
facts (section 6).

### 2. The order between the kinds does not change

The order between the kinds stays as ADR-081 §1 and §3 decided it: own subscription → own API key → the
organization's subscriptions → DFX platform access, with

- the person's preference (`user_settings.model_access`: `auto` walks all four, `subscription` the own subscription and
  the organization's subscriptions, `api_key` and `platform` only themselves, without any fallback),
- the crossing rules (from an own access to a DFX access only with `fallback_own_to_dfx` or the task's consent
  `model_consent`; to platform access after used-up subscriptions of the organization only with
  `fallback_operator_to_platform`),
- duplicates (an own subscription that already is a subscription of one of the owner's organizations is no own access,
  HOT-39, ADR-081 §8),
- the required model (only kinds whose catalog allows the model, never another model, ADR-641 §2 and §6), and
- the hosted orchestrator (only the subscriptions of an organization of its owner, never an own access and never
  platform access, [ADR-320](320-hosted-orchestrator.md)).

*Amended by [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) (owner decision 12.12.2026): for a
session of the provider families `openai` and `google` the order has exactly one route, `relay`: the task's pinned
access kind (`subscription` or `api_key`) with the owner's own credential record of the matching kind
(`openai_subscription`, `openai_api_key`, `google_subscription`, `google_api_key`), executed by the central model
relay of ADR-538 §3.
No organization subscription, no operator pool, no platform access, no other kind; the
preference and the crossing rules do not apply.
While the relay is not deployed, or the record is missing, the hub
fails the start with `combination_unavailable` (detail `relay` or `credential`) instead of ordering anything else.*

*Amended 2026-12-14 for `openai` (owner decision 14.12.2026, ADR-1027 section "Amendment (2026-12-14, pull request
#1069)"): the relay-only order above holds for `google` alone.
A session of `openai` walks the one own step of its pinned kind, the owner's `openai_api_key` or `openai_subscription`
record under `CK`, exactly like the first program's own step (`agent_hub.models.access.own_step`): a missing record
fails with `combination_unavailable` detail `credential`, a record the device cannot open is tried again later, and
once the task has read production logs the step is left out.
The relay is no condition of it.*

*Amended 2026-12-23 (ADR-775 section 3 amendment of 2026-12-23: the first and the second agent
program's provider families are treated alike): the step of `openai` is
no longer left out once the task has read production logs - `openai` is a permitted provider family like `claude`
(`agent_hub.agents.combinations.LOG_PROVIDERS`, `agent_hub.models.access._logs_bar`); a pinned family outside the list
is still left out, fail closed.*

*Amended 2026-12-21 by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (section "Amendment of
2026-12-21: the organization's subscription"): for the subscription kind a session of `openai` first takes the
organization's `openai_subscription` record (`agent_hub.models.access.candidates`, `source` `shared` with the
record's ID, released only through the relay of a central executor that holds the organization's key, [KONZEPT E-95](../KONZEPT.md#e-95));
the own step above is its fallback and the only step of the API key kind.
A `runner_refused` limit of that record (step 3 below) holds not on the refusing device only: a refusal by a central
executor that serves the session's relay bars it for the sessions that relay serves.*

**Amendment of 2026-12-27: one walk for both agent programs.**
It supersedes every sentence above, and every sentence of another ADR, that gives a session of `openai` an order of its own.

- The release through a central executor's relay and the refusal by such an executor, which the amendment of 2026-12-21 above names, ended with the amendment of 2026-12-23 of [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md).
  The organization's record of the second program is released to a session whose device holds the organization's credential key (`access.released_owners`), and a `runner_refused` limit holds on the refusing device only, for both programs.
- A session of the first and of the second agent program goes through the same walk (`agent_hub.models.access.walk`, `pooled`, `candidates`, `choose`), with the order and the crossing rules of this section.
- Its owner's own subscription comes first.
  The organization's subscriptions serve it where `fallback_own_to_dfx`, the task's consent or an own access that is missing, refused or needs a login allows it, and the own one competes with them by the rule of [KONZEPT E-73](../KONZEPT.md#e-73) (section 3).
  An own record no device opens serves no session and still counts as the owner's own access, so the crossing needs the setting or the consent.
  A runner therefore judges the need of a login only of the stored version of a record, never of the one before (`agent_runner.quota.program_renewal`).
- All records of the organization, and for an admin's private organization those of every organization it is served for, stand in one ranking (`access.order_key`).
- Staying on the running subscription, probation, deferral, the `429` marks, the counted sessions, waits, the hold of the owner's own refused record and the decision log with its reasons are the same for both.
- The second program supplies only its records and limit keys (`access._program_reads`, `limits.own_key` and `limits.own_api_key` with the family).
- Every record is served only while the hub's verdict verifies it (`agent_hub.subscriptions.verdict`), for both programs; for the organization's records of the second program the decision asks for it itself ([ADR-1963](1963-the-access-decision-reads-a-prepared-candidate-list.md) section 1b).
- A pinned session walks only the steps of its pinned kind, for both programs.
- The hosted orchestrator runs on either program ([ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 13), on that program's subscriptions of an organization its owner is an active member of (`access.pool_org`, `access.pooled`).
  The placement judges each candidate device by the same rule (`access.orchestrator_orgs`, `agent_hub.scheduler.reach`): the first organization by ID that serves it there counts alone, and the owner's own accesses count only on a device where none serves.
  The rule asks neither the program nor the pinned kind (`access._served`): while such an organization serves it, it takes neither its owner's own access nor DFX access.
  An organization serves it only with a record the hub's verdict verifies and the session's device opens, for both programs; of several such organizations the first by ID does, and one without such a record is passed over.
  One whose only such records are logged out serves it only while no later one has a record with a login ([ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md), amendment of 2026-12-29, point 7).
  The session's device opens the record for exactly these organizations (`agent_runner.model.ordered._served_opened`).
- The Review 2 reviewer's request judges the accesses in the same order (`agent_hub.agents.review_child._access`): own subscription, the organization's where the crossing rules allow it, own API key.
  It asks the same verdict for the organization's records (`review_child._verified`): one that is not verified counts as not held.
- A session of the second program that ran on an organization's record when this rule took effect keeps exactly that record while it stays eligible.
  The migration `20261227164741_session_access_crossed` marks these orders (`hub.session_access.crossed`), and an order for another subscription drops the mark.
  The migration `20261228100237_session_access_crossed_held` marks the ones the hold by urgency paused at that moment as well: not an order that waits for a used-up quota, and none decided later.
  A hold by urgency ([ADR-1148](1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md)) pauses such a session on its record and never takes the record from it (`access._waiting`).
- A limit of a refused model counts for the model the hub sends to the session's device (`access.Facts.model`).
  For the second program that is the first model of its family among the session's request, its owner's setting for subagents and its own combination or, only without one, its task (`access.PROGRAM_MODELS`), else the family's default.
  It is never the owner's default model, which such a session does not run.
- An own subscription of an account that an organization of the owner already holds is skipped for both, by the accounts the hub knows of each program's records, on a device that opens that verified record (`agent_hub.subscriptions.opening`, since the amendment of 2026-12-27 of [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md)).
  A person's released record of the second program counts there only where the session's device opens it (`model.program_personal`).
  Otherwise the owner's own login would be skipped for a record the hub gives to no session.
  The placement asks the same rule before a device is chosen; there such a record counts while one of the candidates opens it (`agent_hub.scheduler.reach`).
- The placement counts a released record only on a device for which the hub's verdict verifies it, as the decision there judges it: with the verified platform state on a platform device, without it on every other one (`agent_hub.scheduler.reach`).
  It asks the catalog for a required model by the rule of the decision (`access.Reader.serves`): an access kind that does not allow the model opens nothing for the session, and an own access of it still counts as the owner's own.
  It walks the steps of the provider family a session is bound to, whatever the owner prefers now (`access.plan`).
- What still differs follows from data the hub does not have for the second program.
  It has no platform access for the family; and its models come from the family's table (`agents.combinations`), not from the catalog of the first program.

These rules move from the runner (`agent_runner.model.access.plan`, `_steps`, `walk`, `selection.order`,
`model.policy`, `model.hosted`) into the hub **unchanged**.
The model picker (`agent_hub.models.choice`) stops
copying them: it calls the same implementation as `decide`, so the list of models and the decision have one source.

"Unchanged" is proven by a frozen table: `tests/platform/hub/models/walk-vectors.json` holds what the runner's walk
and `resolve` of the base commit `53d4d1b6` answered for 9346 cases - every preference, the state of each access,
the crossing rules, the catalog of a required model, the release times, the hosted orchestrator, as a main session
and as a subagent, with credit and without -, and `test_walk_parity.py` expects the hub's `walk`, `pooled` and
`order_of` to answer each case the same.
`walk_vectors.py` next to it generated the table from the base's sources
and says how to do it again; the runner's walk itself is gone with step 5.

### 3. Within the organization's subscriptions: the candidates and their figure

The rule that chooses among the candidates is defined only in [KONZEPT E-73](../KONZEPT.md#e-73); this section says who is a candidate and how the free quota is read.
The owner's own subscription competes by the same rule.

**Candidates** for a session of organization O on device D:

- the further subscriptions `released_in` releases for O, with the key eligibility of `store.shared_for` (D may open
  the owner's records); those of the operator's pool only when the verified platform log grants O the operator's subscriptions.
  Until 2026-12-27 the token files D reported in `hub.operator_quota` were candidates as well.

**Excluded**, each with a logged reason (section 8):

- Reason: `used_up`
  - When: used up for the session's model: `quotas.subscription_state` with the model's family names a release
- Reason: `blocked`
  - When: the provider refused its credential (`401`/`403`), until a new login or a new file content
  - Amendment 2026-12-14: for a record of the organization also until its current version is shown to work after the block (a readable reading or an answered request, section 6), unless the block is confirmed.
- Reason: `deferred`
  - When: the provider answered `429`, until the time it named, at least 60 s and at most 300 s (300 s without one), for new placements only: every other session that runs on it keeps it (section 6), and a start whose candidates are all deferred waits until the first deferral ends, as on a used-up one
- Reason: `rate_limited`
  - When: the provider answered a request of this very session with `429`, until the time it named (amendments of 2026-12-22 and 2026-12-31); it holds for this session alone
- Reason: `refuses_model`
  - When: the provider refused the session's model on it ("not in the plan")
- Reason: `token`
  - When: its token is expired or refused, as the measuring device reported it (`quota.need`, `hub.subscription_need`: the record's `expires_at` is sealed, the hub knows only that report; a report from before the record's newest version is about the token that version replaced and does not count), or the device cannot read the file
- Reason: `not_released`
  - When: the rule of ADR-788 does not release it for O (any more)
- Reason: `not_eligible`
  - When: D may not open the owner's records, or the record does not verify by the hub's verdict (`agent_hub.subscriptions.verdict`, 2026-12-10): "My subscriptions" shows no figure of it, so the decision never ranks it
- Reason: `runner_refused`
  - When: the runner's own check refused the order for it (section 5)

**Among the rest the rule of [KONZEPT E-73](../KONZEPT.md#e-73) decides.**
The free quota it starts from, the selection figure, is computed by `agent_hub.models.access.product`; it equals the figure "net free" of "My subscriptions" for every readable reading, also for a partial one (amendment of 2026-12-21 below).
A window whose reset has passed is whole again.
For a session whose model is a Fable model (`quotas.model_family` answers `fable`) the week is the tighter of the week and the week of Fable.
For such a session a reading whose only week is the week of Fable is measured as well, its 5-hour window and week whole and capped by the week of Fable, as the Fable variant of "My subscriptions" counts it (amendment of 2026-12-21); for any other session a week of Fable is no window of the figure.
A subscription without a reading, or whose reading reports neither the 5-hour window nor the week (nor, for a Fable session, the week of Fable), has no figure; it stays eligible, so it serves when no subscription is measured.

**Amendment of 2026-12-21: a missing window of a readable reading is whole.**
Before it, a window the reading did not report counted as unknown, and a partial reading had no figure.
The provider's usage document reports a window only while one is open: after a reset, until the subscription is used again, it names no 5-hour window, or no week.
So a subscription that "My subscriptions" showed 100 % free after its weekly reset had no figure in the decision, ranked after every measured one, got no session and never opened the window again.
On 2026-12-21 three subscriptions of one owner, released to the owner's organization, got no session for two days this way.
The decision now counts such a window as whole, exactly as "My subscriptions" does (`summary.window_product`), and the two views agree for every readable reading.
The log of an excluded candidate shows the figure "net free" of "My subscriptions", since nothing ranks it.

**Amendment of 2026-12-22: a session refused with a `429` leaves the subscription.**
On 2026-12-22 about 28 sessions ran on the subscription with the highest figure, and the provider refused part of their requests with "This request would exceed your account's rate limit" while its five-hour window was at 68 to 79 %.
A `429` of a subscription of the organization defers it for new placements only and keeps every session on it (section 6), and the answered requests of the other sessions on it end every streak, so the runner continued each refused turn on the same subscription, was refused again, and the tasks stood until a person wrote.
Now a subscription that refused a request of the session itself with a `429` within `limits.DEFER` is excluded for that session alone (reason `rate_limited`, `limits.rate_limited`); the periodic review (`occasions.review`, every 60 s) decides again for it, so the push of the `429` does no more work than before (ADR-1191).
The session takes the next eligible candidate by the same figure; with none it waits until the mark ends, staggered by its own offset (`spread`), and is placed again by the periodic job without a person.
The mark costs only the refused session, so it needs no limit of the untrusted guest; the ranking itself is unchanged.
*Changed on 2026-12-31 (section 6, "a refused session leaves at once"): the mark holds until the time the provider named, and the hub decides again for the session right after the push.*

Why this figure:

- it is measured and computed centrally, once ([E-58](../KONZEPT.md#e-58), ADR-091 §3e);
- people already see it, so everybody can check a decision against the page;
- it is one formula for every subscription;
- a used-up, refused or login-required subscription never competes: it is excluded before the figures are compared.

The figure "net free" of "My subscriptions" is not changed by this decision.
A formula of its own for the choice would be a second figure.

### 4. The counted sessions, simultaneous starts, no figure, ties

- **The counted sessions.**
  A reading is taken from time to time, starts come in bursts (ADR-081 §3 measured it: eleven
  starts filled one window in 90 minutes).
  Which sessions count in the choice and how is defined only in [KONZEPT E-73](../KONZEPT.md#e-73); the former penalties `START_SHARE` and `LIVE_SHARE` of ADR-081 §3 are gone.
  `agent_hub.models.assigned` is its one implementation for every place that chooses a subscription: the access decision, the program of a new task or subagent (`agent_hub.agents.choice`) and of a hosted orchestrator (`agent_hub.agents.hosted_choice`).
  It recognizes such a session by what the hub stores: its current order (`hub.session_access`: carried out by its runner, without a wait) and its state (`hub.session.state`).
  A turn the hub moved to another subscription and that goes on there by itself is recognized by the continuation its runner reports (`hub.session.retry_wait_until`) or by the pause for its access that cut it, for at most 15 minutes after the order.
  A task whose program was chosen for a subscription is recognized by `hub.task_combination.access_key` until its first session has an order.
  A session has one current order, so it never counts twice, and the count is logged next to the figure.
  The measured `fetched_at` of a reading and the time of a placement have no part in it.
- **Simultaneous starts.**
  The hub takes one transaction-scoped advisory lock (`pg_advisory_xact_lock`, the pattern of
  `agent_hub.agents.store`) around reading the candidates, choosing and recording the placement.
  A second start waits
  for the first and then counts it.
  An order for a subscription that needed no comparison is recorded under the same lock, and the creation of a task that chooses a program holds a lock of its own until the task is stored (`choice.CHOICE_LOCK`).
  No network call and no file work happens under the lock.
  It is always taken
  after the lock of the audit chain (`agent_hub.audit.chain.AUDIT_LOCK`): the transactions that place a session
  write audit rows before and after the decision, so without one order two placements could wait for each other.
- **No figure.**
  A candidate without a figure (no reading yet, an unreadable reading) is eligible.
  Among candidates without a figure the one with the fewest counted sessions comes first, so a burst does not go to one of them alone.
- **Ties.**
  Only at an exactly equal value of the rule of [KONZEPT E-73](../KONZEPT.md#e-73): the fewest sessions, then the key ascending, the record ID of a further subscription.
  Between the owner's own subscription and an organization's one of an equal value the own one stays, by the order of the walk.
  The result
  follows from the inputs alone; there is no randomness and no device-local state.
- **One subscription, several devices.**
  A record is one subscription for the figure and the count, whichever devices its sessions run on and whichever organization they belong to, also while the orders of its owner's sessions name no record.

### 5. Protocol: the access order

The hub tells the runner its choice the way it already tells every other per-session choice
(`github_identity`/`task_github_identity`, `model_id_pref`/`model_required`, `vm_id_pref`): as a field of the session's
entry in `GET /v1/device/state`, announced with the existing hint `reconcile {}`.

- **`sessions[].access`** = `{seq, kind, source, subscription_id | file, wait, cause}`:
  - `seq`: a number that grows with every new order of the session;
  - `kind`: `subscription`, `api_key` or `platform` (the closed list of the contracts);
  - `source`: `own` (the owner's own record of that kind) or `shared` (a further subscription, named by
    `subscription_id`); absent for `platform`; until 2026-12-27 also `file` (a token file of this device, named by `file`), which the contract still knows;
  - `wait`: null, or `{until, dfx_choice}` when nothing the session may use is free (ADR-081 §3 and §4);
  - `cause`: why the order was made - `trigger`, `reason` - with what the session ran on before and until when that
    is used up, `former {access, why, until}` - the fields the continuation sentences of ADR-081 §5 need (`why`:
    `exhausted`, `removed`, `unusable`, `released`, `model`; `until` only with `exhausted`).
- **Versions.**
  `subscriptions.api` is raised to 6.
  A runner that obeys the order announces the feature
  `model.access_order` (`agent_runner.sync.ws.FEATURES`).
- **A child starts before the next device state lists it.**
  The hub therefore adds `child_access` to the answer of
  the registration of `subagent.request` (`agent_hub.operations.register._answer`, next to `child_profile`) - only for
  a runner that announced the feature, because the runner's parser of that answer is strict
  (`agent_runner.operations.register.parse_decision`).
  The stand-ins the runner builds today from the parent's entry
  (`subagents.controller.child_desired`, `model.policy.kin`) end.
  One of them carried the task's model to a child
  that names none, as a required model (ADR-641 §2, `model.policy.task_model`); so the answer also carries
  `child_model {model_id, required}` next to `child_access`, under the same condition: the model the hub decided
  the child's access for - the request's, else the task's, both required, else the owner's default - and the runner
  starts the child on it.
  The answer is read after the order was recorded: an order with an access binds the child
  (section 11), and `child_model` then names the model of that binding - required whenever it names a model, so
  also the owner's default the ordered kind runs and the model of the binding taken over from the parent; no model
  when the ordered kind (a subscription, an API key) does not run the decided one.

  *Amended 2026-12-11 by [ADR-1032](1032-a-personal-model-for-subagents.md) sections 2, 3 and 6: the model the hub
  decides the child's access for is the request's, else the model of the task owner's setting for subagents
  (`settings.subagent_model_id`, read once when the child is created and kept as
  `hub.session.subagent_setting_model`; not on a task handled by `orchestrator`, ADR-1012 §4), else the task's - the
  request's and the task's required when a person chose them, the setting's always -, else the owner's default.
  For a
  model of the setting `child_model` also carries `source: "subagent_setting"`, so the runner can tell the parent
  where the model came from when no access serves it.
  While the requesting device has not announced `model.access_order`, a `subagent.request` whose child would take the
  setting is denied with `model_not_allowed`, and a child placed on another device goes only to a device that
  announced it (the rule of the task's model, ADR-641 amendment 2026-12-12): such a runner gets no `child_model` and
  would start the child on another model.*

  *Amended 2026-12-27 by #3318 (ADR-1191 section 4): a child the hub places on another device than its parent's starts
  from that device's state, never from the registration's answer.
  The hub therefore decides its access right after the answer, on the notification worker
  (`agent_hub.models.pending`, `agent_hub.sessions.child_retry.begin`).
  For a child that waits without a device it decides in the transaction that places it (`agent_hub.sessions.child_retry.place`).
  The first answer names `child_access: null` for either, a repeated registration the order as it stands then, and the state of its device lists the child only once the order exists.*

  *Amended 2026-12-31 by #4719: a decision made again first looks without a lock whether the session's order would change, as the periodic review does, and only then takes the locks.
  An own login stored until a child's first decision counts for it, also one stored after the child was requested.
  A session looked at for one row is not looked at again for a later row of the same read whose fact that look already saw.
  The decisions made again have a thread of their own beside the notifications.
  While a child's first decision is open the hub names it: in `access_decisions` of `GET /v1/me`, and as the reason `access_pending` of the child for its parent's device.
  The lane, the signal and the job this amendment gave the first decisions of subagents ended with #4724 (below): no such decision is left for after an answer any more, and the two names show only a row an older hub left.*

  *Amended 2026-12-31 by #4724: the step after the answer shared one queue and one worker with every other decision, and children waited 14 to 24 minutes behind them in production.
  The registration therefore decides the access of a child on another device in its own transaction again, as for one on its parent's device, and its first answer names that order.
  The job `sessions.first_start` (`agent_hub.sessions.first_start`) finds a placed child without an order at the hub's start and every five seconds, starts it and logs it as a defect; it also carries out the starts an older hub left open.
  A child that waits without a device keeps its named reason and is decided where it is placed.
  The queue of the other decisions keeps up (`agent_hub.models.pending`): a drain reads its list once and decides each row at the version the row has when its turn comes, claimed so that no second drain decides it as well;
  it looks at a session without a lock first and takes the lock of the audit chain only when the order would change; it judges a session once for all rows of its list; and every wait for a lock is bounded.
  The thread of these decisions tries a row up to three times, with waits of 80, 320 and 2,000 ms: PostgreSQL grants a lock in the order of the waits, and a wait took about a second in production, so brief waits alone would decide nothing under that load.
  Once a holder stopped three decisions in a row, the rest of that try takes only locks that are free.
  A row takes its turn for at most a second; what is left of its sessions goes on in the next drain, behind the rows not begun yet.
  Without that bound a subscription stored again, which names every live session of its owner, held up the whole queue three times on 2026-12-31, for 11 to 18 minutes each, although it changed no order.
  Its sessions are found once.
  A renewed own subscription still ends the blocks of the one before under the lock of the audit chain and the task rows, in the order of before, but whether there is one to end is read without a lock first, so a login that ends none takes neither.
  A login stored before a child counts for the child's first decision also while its row is open (below, #5159).
  What a drain read of the hub's state holds for the rows that were open before it read it; a row opened later is decided by a new reading.
  The job `models.access_pending` keeps the shorter bounds of [ADR-4716](4716-the-mirror-runs-in-a-process-of-its-own.md) section 7.
  Until then a drain worked through a list whose rows the devices' reports had opened again meanwhile, so it decided the sessions and closed none of the rows.
  The claim is an advisory lock and no row lock: a report writes the rows of the queue while it holds the lock of the audit chain, so a decision that held a row and waited for that lock would close a circle.
  The hub's textfile names how long a start is without a decision and how long the queue closes nothing, and an alert fires on each (`08-monitoring.md` section 3); `diagnose` names both.*

  *Amended 2027-01-01 by #5159: the blocks a stored own login ends hold no more from the commit of the login on.
  The one read of the limits that hold leaves them out while the row of the login is open (`agent_hub.models.limits`), so every decision sees it, whoever makes it and on whichever path: the registration of a child, its next attempt, its later placement and the net.
  Until then the registration of a child ended the blocks itself: it locked the task row of every live session of the owner and wrote an audit row per session, all under the lock of the audit chain.
  So the row of an unrelated task that another transaction held could stop the registration, and with it every writer behind it.
  Only the worker of the queue writes the end of the blocks now, with the rows `session.model_switched` of the cause `renewed`, and it locks only the tasks of the sessions whose refusals made the blocks.
  A block kept after the login was stored holds, as before.
  A drain reads every page of its list in one snapshot, so rows opened again meanwhile cannot keep it from its first decision.
  The hub measures a start without a decision also when it decides it, so none that waited more than 10 seconds is missed between two looks of the job.
  A hub whose job no longer measures names no 0 but the age of its newest measurement, and an alert of its own fires on that age; `diagnose` names it to a platform admin.
  An automatic attempt is placed when its time comes, not up to 15 seconds later, and counts as a start without a decision from then on.*

  *Amended 2026-12-23 with the Review 2 fallback of [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md):
  the model the hub decides for may differ from the request's - the hub puts the base's `review2_model` in place of
  a preferred one it cannot use -, and `child_model` then names the hub's model.
  The runner starts the child on the model of `child_model` whenever it names one, also against the request's
  `model_id`, keeps it with the child's first instruction, and its resume, a stalled start set up again and a new
  order of its gateway take that one (`agent_runner.prompts.resume.child_model`); a child placed on another device
  takes the required model its entry lists.
  Only an answer without a model (an older hub, a forgotten answer) leaves the request's model to count.*

  *Amended 2026-12-29 with the retired models of [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) (pull request #4241):
  a `child_model` with `model_id` null is the hub's decision as well - the runner starts the child on its program's default, also against the request's `model_id`, and the start keeps that.
  Only an answer without `child_model` (an older hub) leaves the request's model to count; when the answer of a hub that decides the model is forgotten, the model of the child's own entry counts before it.*
- **The runner checks, and never chooses** (ADR-090 §3).
  For an order of `source` `shared` it opens **only the ordered
  record** - today it opens every record of the list (`operator.refresh_shared`); this gets stricter: besides the
  ordered records it opens only those its live sessions are bound to or hold as their installed holder, to check
  their sealed use while a gateway may hold their token (a session without an order, a child whose order waits
  without an access; what the gateway holds is the installed holder, never the binding alone) - and checks that
  the row of `subscriptions.shared` names the session's organization, that the sealed use allows it, that the record
  verifies and that its token is current.
  For `own` it checks that the record opens on this device; an order with the source `file`, which only an older hub gives, it refuses as `missing`.
  If a check fails, it provisions nothing for that order and reports
  `access_refused {session, seq, reason}`.
  The hub then decides again without that entry (`runner_refused`).
  A
  start or resume on DFX access is refused as well when the task has read production logs (`logs_read`, ADR-775 §3);
  that refusal is a fact of the task and keeps no limit: the hub only decides again, and its decision leaves DFX
  access out for that task.
  The runner never takes another entry in its place.

### 6. After the choice: the runner reports, the hub decides

Amended by [ADR-1148](1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md) (2026-12-14): the hub also orders a wait while the access is usable, when the urgency rule holds a main session on the organization's subscriptions (reason `urgency_hold`), and decides again with the trigger `urgency` when a task's urgency changes.

- **Facts from the runner.**
  The runner sends what its gateway observed as a new outbox item
  `access_observation {session_id, seq, status, at}`, with `status` one of `401`, `403`, `429`, `402` or
  `model_not_in_plan` (as strings; with `model_not_in_plan` also `model`, the model the access refused - the hub must
  know which model an access does not cover).
  It marks nothing and moves nothing.
  Amended 2026-12-14 (guest change OWN-REFUSAL): a record the gateway answered itself (`gateway_refusal`) is no observation of the provider and is sent as no `access_observation`.
  Amended 2026-12-14 (record version): a `401`, `403` or `402` of a further subscription also names `record_version`, the version of the record the session's gateway held when the guest journaled the answer (see the amendment entry below "Limits in the hub").
  A **success** needs no item of its
  own: the `usage` item of an answered request (output tokens) of a session is the success that ends a streak of the
  access the session runs on.
  The hub never counts the device's time later than its own.
- **Limits in the hub.**
  The hub keeps the limits in a new table `hub.access_limit` and applies today's rules
  unchanged in value: a streak of 3 `429` within 300 s without a success marks an access used up for 900 s
  (`model.exhaustion`, `model.limits`); a `401`/`403` blocks a subscription until its record or file changes, a `429`
  defers it for 300 s for new placements; an observation within 60 s after a provisioning counts against nothing; one
  session acts against at most one subscription per 600 s, because the guest that reports is untrusted
  (`Pool.observe`, ADR-052 §6); a `401` after a renewal and a refused model are handled as `model.revocation` does
  today (ADR-081 §4 points 7 and 8).
  A reading that shows the access used up replaces a streak mark by the
  provider's figures; a streak mark a reading does not confirm keeps its probe time, because the figures may lag
  (`limits.apply` of the runner, unchanged).
  Three things follow from what the hub knows: the grace of 60 s is
  measured from the time the order that put the session on the access was made; a refused model is kept for 6 hours and, for a record, only while its
  version is the refused one (the runner kept it in memory with the same time); and a record's block ends with a
  new version of the record or when its current version is shown to work after the block (below).
  A token file had no identity of its content at the hub, so until 2026-12-27 its block ended with a reading of the file taken after the block.
  Amended 2026-12-17: a `401`/`403` of a session that ran on no other access before counts also within these 60 s (amendment entry below).
  Amended 2026-12-28: so does a `model_not_in_plan` of such a session (amendment entry below).
  Amended 2026-12-31: a `429` within these 60 s still marks nothing for anybody, on a first placement too, but the refused session leaves; a deferral ends at the time the provider named, and a reading ends a provider's wait only when it is settled and shows no full window (amendment entry "a refused session leaves at once" below).
  Amended 2026-12-14: a `401`/`403` of a record of the organization is judged by the record version it names, and its block carries that version, not the record's version when the hub processes it (amendment entry below).
  An observation without a version (a runner before the amendment) is judged by the time of the hub's write instead: a `401`/`403` of a record of the organization written within 60 s before the refusal or after it blocks nothing and is no act of its session, as for an own subscription (the request may still have carried the token its renewal revoked).
  A block of a record of the organization ends by itself when a readable reading of the record, or an answered request of a session whose order in effect at the request's time named the record, comes after the block and after the record's current version was written (amendment 2026-12-14).
  A reading the usage endpoint refused (`unavailable`) ends nothing, and a usage item without the time of its request ends nothing either.
  The end is kept with its cause in `hub.access_limit.ended_by` (`reading` or `success`); nothing is deleted.
  After a reading or an answered request ended its block the record is on probation until an answered request on it made after that end, at most for 24 hours after the end.
  The request that ended the block does not end the probation; a record that really works leaves it with the next answer of the session placed on it.
  While it is on probation the decision places one session at a time on it: a further session finds it deferred until 600 s after the newest order that placed a session on it since the end.
  A block made within 24 hours after an earlier block of the same record version was ended, by a reading or an answered request, is confirmed when the refused session ran on an order the hub made since that end: only a new version ends it.
  Amended 2027-01-01: the earlier block is one of the same login, so a write that raises the version and keeps the login confirms as well, and it neither ends the proof nor lets a reading end a later block of that login (ADR-4686 section 3).
  A session on an older order may still hold a token a renewal revoked, so its refusal makes an ordinary block that the next reading ends.
  So a version whose model requests the provider really refuses costs, per 24 hours, the sessions refused before its first block moved them, the one session on probation (one more for each further 600 s in which it made no request), and, only when an answered request after the end ends the probation, the sessions placed at once after it.
  The next block of that version by a session placed since the end is confirmed.
  A healthy record pays for this with the wait of its sessions for the sessions on probation, placed one at a time 600 s apart after a block was ended, and when a session placed on it since that end is refused for another reason of the same version within 24 hours of the end, also after the probation ended, the record is blocked until its next version, as before this rule.
  The untrusted guest can forge an answered request only for a record its session's order named at that time and cannot end a confirmed block, so forged answers cost at most that bound.
  The `402` of a per-device DFX key limits it for 120 s, again at each further `402`:
  that is the whole rule of ADR-081 §2 for the time until 00:00 UTC while the issuer's room of the day is used up
  (the limit of the key is not raised until then, so each further `402` marks it again), and with step 4 only the
  hub applies it - the room itself is known to the issuer alone, never to the hub.
  A `401`/`403` of an **own**
  subscription blocks it until its record changes - unless the record was written within 60 s before the refusal
  or after it (the request may still have carried the token its renewal revoked).
  Only the owner's sessions run on
  it: the hub moves a session on it when another access is allowed, and otherwise the session keeps its order and
  its runner continues it on the renewed record (ADR-081 §4 point 7); the stored record ends the block.
  The block counts for every session of the owner, as the amendment of 2026-12-16 below says.
  A
  subscription of the organization that refuses a session's model serves it again when the refusal's time has
  passed: without another one the session keeps its model and waits until then (ADR-081 §4 point 8).
  Nothing is
  deleted: a limit ends by its time, by a new version of its record or by an end a newer fact sets
  ([E-66](../KONZEPT.md#e-66)).
- **Amendment 2026-12-14: a refusal names the record version its gateway held.**
  A renewal of a record of the organization exchanges the refresh token at the provider, which revokes the former access token at once, and the hub's write of the renewed record follows later.
  Requests that still carry the former token are refused with `401`, measured on production from 91 s before the hub's write to 138 s after it, on the renewing device and on others; a time window around the write cannot tell such a refusal from a refusal of the record of now.
  So a `401`, `403` or `402` of a further subscription names the version of the record the session's gateway held when the guest journaled the answer (`record_version` of `access_observation`, towards a hub with `model_fallback.api` 5).
  The runner keeps, per session, the version its gateway was provisioned with, since when, and the version of the same record before it; it measures and reports and judges nothing (`agent_runner.model.orders.provisioned`, `version_at`).
  The hub judges by mechanism (`agent_hub.models.limits`): a version older than the record's current one is the refusal of a token a later write replaced, and a version the hub does not hold yet is no fact about any version it holds - both block nothing, make no limit and are no act of the session, and the session keeps its order.
  A refusal of the current version blocks nothing while the record was written within 180 s before it or after it (`REACH`): the runner names the version its gateway held when the guest journaled the answer, so a request sent with the former token just before the gateway got the new one names the new one.
  The latest refusal of the former token on a device other than the renewing one was measured 138 s after the write; 180 s is a margin over that, not a bound.
  The cost: a freshly written record whose token is really dead is not blocked for up to 180 s, and as the runner's continuation gives each refused session at most 3 tries in 300 s, some sessions may show the error instead of being moved.
  Later, a refusal of the current version blocks that version, and the block carries the version the observation names, never a newer one: a refusal that reaches the hub before the hub's write of the renewal blocks only the old version, and the write ends the block.
  The session gets the current token by the existing path: the write notifies every eligible device (`credentials_changed`, the hint `credentials {owner_id}`), the device reads the record again and its renewal provisions every session bound to it.
  A record removed meanwhile has no version to compare and is judged as before; an observation without a version (a runner before the amendment) keeps the time guard of 60 s around the hub's write.
  The version is the device's word: one that names an older version only keeps its own observation from blocking, which a device can do already by not reporting, and a newer or out-of-range version blocks nothing or is refused with the item (1 to 2^31 - 1, the record's column).
- **Amendment 2026-12-15: a held subscription is a wait, waits are spread, and the admins learn of an outage** (pull request #1239, contract note `contracts/changes/ADR-818-outage.md`).
  A window of the whole subscription at 100 % or more without a known reset makes a subscription used up for a time nobody knows, for the decision and "My subscriptions" alike (`agent_hub.models.quotas.subscription_state`).
  A subscription that serves a session but is used up, blocked or refused by the runner for a time nobody knows has the time of its next try (`limits.PROBE`, 15 minutes) as its release for the rule of a wait (`agent_hub.models.access.HELD`), so a session with nothing else gets a wait instead of an order without one.
  The time of a next try is no release: among used-up accesses the order names the one with the earliest known release, and one used up for an unknown time only when no other has a known one - within the organization's subscriptions and between them and the owner's own subscription, for both agent programs alike (`agent_hub.models.access.pool`, `order_of`).
  On equal releases it names the lowest record ID, and the owner's own subscription before the organization's.
  The session still waits no longer than until the next try of the other one, so it takes that one as soon as it is free.
  A subscription that is used up as a whole is judged by that alone; that it also refuses the session's model counts only while it is not used up, for the owner's own subscription (`own_step`) as for the organization's (`candidates`).
  The `wait.until` of every order is the release plus an offset of the session's own of up to 120 s (`agent_hub.models.access.SPREAD`), derived from its ID, so the sessions of one release resume one after the other; a decision made after the release and before the session's offset keeps its waiting order.
  The release the order names for the access it leaves (`cause.former`) stays the true one.
  When a session waits while every subscription of its organization is used up as a whole or exhausted or blocked by a limit the hub keeps, every admin of the organization gets the notification `model.access_none` once per outage, with the earliest true release or none (`agent_hub.models.access.org_outage`, `agent_hub.notifications.rules.no_access_rule`).
  Every subscription means those of both agent programs: one that is usable, of either program, is no outage, the release named is the earliest of all, and an organization that holds subscriptions of one program only is told alike.
  A subscription of the second program counts while sessions can run on it: while the switch `multi_agent` is on, and one that is not the primary record while a device of the organization opens it.
  The hub asks it with every decision that waits and, once per organization with a waiting session, in every pass of the periodic job, in a short transaction per organization (`agent_hub.models.occasions.outage`), so an outage that shows only after the orders were made is told within a minute.
  The job asks the session's own organization; a waiting session of the hosted orchestrator, whose decision asks the organization it uses, adds nothing to the job's check of that organization: an outage there that shows later is told within a minute while one of its own sessions waits, else with the next decision that waits on its subscriptions.
  Two writers of one organization's notice take the lock of the audit chain and then the lock of that organization in turn (`agent_hub.notifications.rules.NOTICE_LOCK`), so a decision and the job never write it twice and never wait for each other in a cycle.
- **Amendment 2026-12-16: a refused or login-required own subscription is no access for any session** (contract note `contracts/changes/ADR-818-own-refused.md`).
  On 2026-12-16 the owner's own subscription expired at 16:31 UTC, its measuring device reported the expired token at 16:39, and a session's `401` blocked it at 16:55:49.
  The session on it moved to a subscription of the organization at 16:55:51, but three review children started at 17:06 and 17:07 were each placed on the refused record, because the block counted for the refused session alone; each exited with `401` and no token used.
  So the own subscription is no access for every session - a new start, a child session, a session on another access and every decision made again - while its provider's refusal of its current version holds or while that version needs a login (`agent_hub.models.access.own_step`, `own_refusal`).
  A login is needed while the measuring device reported the token of the primary record expired or refused, or its renewal refused, since its newest version was stored (`hub.subscription_need`, the rule a further subscription already had as the reason `token`; the same causes for both agent programs).
  The walk skips such a record as a missing one for the free subscriptions: it puts the owner into no cost class `own`, so it never bars the organization's further subscriptions (the owner's order of 2026-12-16 about this incident: "wie kann es sein dass es an einem abo login hängt? nimm die abos die frei sind").
  This is asked before the device is, for either agent program: a refused or login-required record that the session's device cannot open, or whose order the device's runner refused, is no access there either and bars nothing.
  With nothing else free the session waits on such a device for the next try, as for every own record its device cannot use, and does not keep an order the device cannot carry out (`Step.shut`).
  It opens no paid access: the DFX access (`platform`) stays barred for such an owner without the setting `fallback_own_to_dfx` or the task's consent, which the session is offered as the choice (`dfx_choice`), as for an owner of the class `own` (`access.barred` with `refused`).
  The pinned combination, the bound family, the catalog of a required model, the rule of production logs and the rule `fallback_operator_to_platform` stay as they are.
  A session that already runs on the record moves to the next allowed free access at its next decision - the observation of its `401`, or the periodic review - and keeps its order only while no allowed access is free (`_holds`); a start with nothing allowed and free gets no access (`model_access_unavailable`) instead of a start that fails with `401`.
  This departs from section 2 for this one state: the state `r` of `walk-vectors.json` is no longer answered like a free own subscription, and `test_walk_parity.py` checks those cases against the same walk with the own subscription skipped.
  A block of the own subscription ends with its record's next version (`limits.renewed`, the renewal or the login) or, while it is not confirmed, with a readable reading of its current version taken after the block (`limits.read`), so one wrong `401` keeps the owner's sessions away no longer than until the next reading.
  Amended 2026-12-16 after the Review 2 of #1426: by the rule of a record of the organization ("Bounded flapping" above) the block is confirmed, and only the next version ends it, when a session whose order in effect was made since an earlier end made it within 24 hours after that end.
  The earlier end is one by a reading of a block of the same version, made since the login of the record was written (`limits._OWN_WORKS`); no answered request ends a block of an own subscription.
  Amended 2027-01-01: both blocks are ones of the same record, which a block of an own subscription names in `identity`, so a block of another record of the owner confirms nothing (ADR-4686 section 3).
  The own subscription has no probation as a record of the organization has (`limits.probation` reads records only).
  So an own subscription whose usage endpoint answers while its model requests are refused costs, per version and 24 hours, one round: every session placed on it between the end by a reading and the first refusal of such a session, which confirms the block - not one round after every reading.
  A refusal of the own subscription that names the version its gateway held is judged by that version, as a refusal of a record of the organization (amendment 2026-12-14): a late `401` of a token a rotation replaced blocks nothing.
  The model picker offers the own subscription as `no_access` while it is refused or needs a login, and a further subscription that needs a login offers nothing (`agent_hub.models.choice`).
  The decision log names the own subscription as the excluded candidate of source `own` with the reason `blocked` or `token`, which `GET /v1/sessions/{session}` shows without a name.
  A child is not preferred onto the subscription its parent runs on: the rule of [KONZEPT E-73](../KONZEPT.md#e-73) decides for it as for every session.
- **Amendment 2026-12-16: one rule across every eligible subscription** (contract note `contracts/changes/ADR-818-own-refused.md`).
  The rule itself was replaced on 2026-12-31 and is defined only in [KONZEPT E-73](../KONZEPT.md#e-73).
  It holds at every selection of a subscription - a main session, a child session including reviews, a retry, a reselection - with no preference for owner, parent, current access or source.
  The sessions are counted under the advisory lock, logged and shown.
  The owner's own free subscription competes with the organization's subscriptions by the same rule (`access._higher_pool`) wherever the crossing rules already let the session reach them (the setting `fallback_own_to_dfx` or the task's consent); without that the own subscription stays the only one, as before - the billing restriction is kept.
  At an equal value the own subscription stays, by the order of the walk.
  A subscription without a reading never outranks a measured one, and a used-up, refused or login-required one never competes (the amendment before).
  The order between the kinds, the pinned combination, the bound family, the catalog of a required model, the rule of production logs and authorization are unchanged.
  A session that runs on a subscription keeps it while it stays eligible (section 6): a better one elsewhere moves no running work.
  Every other selection - a start, a child, the end of a wait, a move after a refusal or a used-up access - follows the rule; a session whose wait ends no longer keeps the subscription it waited on when the rule names another one.
  The decision log and `GET /v1/sessions/{session}` show for each eligible candidate its free quota (`free_percent`), the counted sessions (`placements`) and the compared value (`rank`), and the owner's own subscription as the candidate of source `own`.
  `most_free` and `in_flight` say what put the chosen one first, its free quota or the counted sessions, never both (since 2026-12-31).
- **Amendment 2026-12-31: a refused session leaves at once, and a deferral only keeps new placements away.**
  In the waves of refusals of 2026-12-31 sessions waited for hours for the subscription that had refused them, or were placed on it again, while others were free.
  Four rules caused it: a `429` within the grace counted for nobody, not even for its session; one of a session that had acted on another subscription within 600 s was dropped with its long wait; after a deferral nobody was decided again before the periodic review; and any reading that did not show the whole subscription used up ended the provider's wait, also one taken right after the refusal.
  **What a deferral is for.**
  A deferral says that a subscription is crowded now, not that it is used up: it keeps new placements away for minutes and moves nobody but the refused session.
  It is written when a subscription of the organization answers `429` to a session that acted against no subscription within 600 s before and that is past the grace of its order.
  The grace begins with the order that put the session on the subscription; an order that only begins, moves or ends a wait there starts no new one (since 2027-01-01, `limits._ORDERED`).
  Otherwise each refusal of a session that waits for its only subscription and resumes there would fall within the grace of its own newest order, and no streak would ever mark that subscription.
  *Amended 2027-01-01 by #5193: this holds for a subagent as well, whose waiting order names no access and is stored as not applied.*
  *Such an order provisions nothing: it begins no grace, and a session that then moves to another subscription has the grace of the order that names it.*
  *Amended 2027-01-01 by #5388: the hub reads the earlier orders backwards and stops at the first that settles the grace.*
  *That is an order on another access or one not carried out, or one on the same subscription after which the grace of this observation is over in any case.*
  *Amended 2027-01-02 by #5570: that is one made at least 60 s (`limits.GRACE`) before the time of the observation, and no longer one made 240 s before the refused order.*
  *From #5388 until then a refusal dated more than 180 s before the order it names could be taken for that of a session that had moved: a `401`, a `403` or a refused model within the grace marked nothing, although the session had run on no other access.*
  *Now where the read stops changes no effect, however early a device dates its refusal; one dated before the first order of its session reads the whole history of that session.*
  Within the grace a `429` marks nothing for anybody, also on a first placement: the time of an observation is the device's word, so a session could date its first refusal where it costs it no act and mark a second subscription with its next one.
  A used-up subscription that no reading shows yet therefore refuses each new start once, and each of them leaves it at once; counting a first placement's `429` on the time the hub received it is left to a later change.
  A `429` of a subscription that is marked used up already writes none and is no act of its session: in a wave each session stays able to mark the next subscription it is refused on.
  It ends at the time the provider named, at least 60 s after the refusal (`limits.SHORTEST_WAIT`) and at most 300 s, which it lasts without a named time.
  A wait longer than 300 s marks the subscription used up until its end besides, and then every session leaves it.
  **The refused session.**
  Whatever its `429` means for everybody, the subscription is none for that session until the time the provider named, at least 60 s and at most 8 days, or for 300 s without one (`limits.rate_limited`).
  The hub decides again for it right after the push, through its row in `hub.access_pending`, also after a short `429`.
  With no other free subscription it waits for this one: its first order bound it to the provider family (section 11), so a refusal never moves it to paid access.
  **An ambiguous long wait.**
  A long wait within the grace of a session that moved, or of a session that acted elsewhere within 600 s, marks nothing for anybody, so one session cannot take many subscriptions away.
  Other sessions that were told the same do not change that: such a wait is no act of its session, so the limit of one act would not bound what sessions that agree could mark.
  Only the refused session leaves the subscription; whether an agreement of several sessions may mark it for everybody, and within which bound per session and per task, is left to a later change.
  When the wait of a `429` within the grace ends with the used-up mark of an access the session ran on before, it answers a request to that access: it is `late`, marks nothing, and keeps only this session away from the new subscription, for 300 s.
  **The end of a provider's wait.**
  A reading ends such a mark only when it was taken at least 300 s after the refusal (`limits.SETTLED`: the figures lag behind the refusals) and shows no full window.
  For the refused session itself a reading dated after the hub's own time ends nothing yet: the clock of its device runs ahead, so the reading may be older than the refusal (`limits.Turned.holds`).
  The full week of one model does not count when it resets at the end of the wait, because then the refusal was about that model alone.
  So a forged wait still ends at the next settled reading that shows quota.
- **Amendment 2026-12-17: a refusal of a first placement counts within the grace.**
  On 2026-12-16 eight review children of one task started between 16:41 and 16:58 UTC on the owner's own subscription, which had expired at 16:31; the ones the report names exited about 20 s after their start with 0 tokens.
  All of them started after the measuring device reported the expired token at 16:39, and the last two after a session's `401` blocked the record at 16:55:49, so the amendment of 2026-12-16 above (a refused or login-required own subscription is no access for any session) stops each of these placements.
  One gap is left: a token that dies before any measuring device reports it and before a session older than the grace is refused.
  Then only new sessions hit it, each fails within seconds, and every refusal fell within the grace of 60 s after the session's first order, which exists because a request may still carry the access a session ran on before - but a first placement ran on none, so no refusal blocked the record and the next session was placed on it again.
  Now a `401`/`403` within the grace counts when no earlier order of the session named another access with a kind and every earlier order was carried out (`limits.Observed.before`, `limits.ordered_before`); a session that moved keeps the grace, and so does a `429` (until 2026-12-31, amendment entry above).
  The guards around the record's write (`GRACE`, `REACH`), the version a refusal names and the limit of one act per session stay as they are.
  The block is what its owner sees: "My subscriptions" names the need `provider_refused` of the blocked record and its tile "Needs a decision" counts it, as before.
  No further notification is sent, because a renewal or the next readable reading ends many blocks by itself.
  *Amended 2026-12-28 (amendment entry below): a `model_not_in_plan` of such a session counts within the grace as well.*
  *Amended 2027-01-01 by #5193: only an earlier order that named an access has to have been carried out.*
  *So the first real placement after orders without an access is a first placement too, and its `401`/`403` blocks a dead token at once.*
  *Known limit, amended 2027-01-01 by #5388: an order without an access looks the same in the log when it was made for a runner that chose its access itself.*
  *After such an order the first order that is carried out counts as a first placement as well, although the session may have run on another access before.*
- **Amendment 2026-12-28: a model refused at the start of a first placement counts within the grace.**
  Review 1 of pull request #3768 found the same gap for a refused model: every observation within the grace but a `401`/`403` of a first placement was graced, also `model_not_in_plan`.
  A model the provider refuses fails the session at its start, within seconds, so no `refused_model` limit was made, the task showed no wait for the model, and the hub's next attempt (`agent_hub.sessions.recovery`) ran the same model on the same access again - for both agent programs, and on 2026-12-28 for every session of the second program on a subscription.
  Now `model_not_in_plan` counts within the grace under the same condition as a `401`/`403` (`limits.FIRST_PLACEMENT_FACTS`, `limits.Observed.before`).
  The limit holds for that model for 6 hours, the hub decides again for the sessions on the access, the session and the next attempt wait for the end of the refusal or move to another access that runs the model, and a session that moved keeps the grace.
  The wait names the refused model the same way on every subscription, for both agent programs.
  An own subscription used up only by its refusal of the session's model (`Step.why` `refuses_model`, no release besides it) leaves the session with `cause.former.why` `model` and the audit `session.model_switched` with the cause `model_unavailable`, as a subscription of the organization that refuses the model does.
  Before, the own subscription named a used-up subscription (`exhausted`), and the task showed no reason for the model.
- **Amendment 2026-12-17: a new login of an own subscription ends its used-up mark.**
  The limits of an own subscription are kept per owner (`own:<owner>`, `own:<family>:<owner>`), not per record version, and a new version ended only its block.
  An `exhausted` mark - of a streak, or of a provider's `retry_after` of up to 8 days - held until its time, and a reading that shows the access free ends a `retry_after` mark, but the usage endpoint refuses a setup token, so no reading ever ended it.
  So an owner whose subscription was used up and who stored a login of another account with free quota kept every session waiting until the former account's release, and the new login was never tried.
  Now a new version of the owner's own subscription also ends its `exhausted` marks that still hold, of either kind, with `ended_by` `version`, in the transaction of the record's write before its audit rows (`limits.renewed_marks`, `occasions.new_version`), so a failed decision after the commit cannot leave them.
  An outbox push takes the lock of the audit chain and these rows in either order, so both credential routes run a write that PostgreSQL aborts as a deadlock victim once more, as the outbox route does.
  Its waiting sessions are decided again at once with the stored record (`occasions.credential`) and run on the new login.
  If the new login is used up too, the rules above mark it again: at once by a `429` whose `retry_after` is longer than the streak window of 300 s, else by a streak of 3 counted `429` within that window.
  The marks stay when the hub can tell that the new version is a login of the same account: a device's renewal of the stored login, or an upload that names the account the current version was named with (`agent_hub.subscriptions.accounts.same`, HOT-39).
  Only the stored naming of the current version's upload counts for that: a measurement of that account leaves it, a measurement of another account replaces it, and an upload replaces a stored naming also when its time is ahead of the hub's (ADR-081 §8 amendment 2026-12-18).
  The owner tool's sync stores the same login again every few hours; ending the marks there would place every waiting session of the owner on a used-up account at each re-store.
  A new version of another or of an unknown account (a setup token names none) ends them; until the access is marked again it costs the refused requests of its waiting sessions, one with a long `retry_after`, else at most 3 counted within 300 s, and a person stores such a version, never a periodic job.
  A `429` of an own subscription names no record version, so it is judged by the time of the record's write as every observation without one.
  While the record was written within 60 s (`GRACE`) before the `429` or after it - so for every request made before the write as well - it is nothing (`none`): that request may still have carried the former login, and a late `429` of the former login never marks the new one.
  The windows of the former login (`hub.quota_snapshot`) and its observed limit (`hub.quota_limit`) still hold until the first reading of the new version, which the measuring device takes at once.
  Changed on 2026-12-28: a new record, stored after the one before was removed, inherits neither the windows nor the refusal kept by the owner (`agent_hub.subscriptions.outcomes.forget`, ADR-1892 §6d).
  A readable one replaces them and decides again for the waiting sessions, as before; one the usage endpoint refuses (`unavailable`) drops the windows and releases the limit, and now decides again for the sessions that wait on the own subscription as well.
  A subscription of the organization and the removal of the record keep their rules; the blocks keep theirs, and the sessions with the row `renewed` are still only those whose refusal made a block.
- **When the hub decides again.**
  On a new reading, on an observation or a refusal of the runner, when a release
  changes (ADR-788 §4), when a setting, a consent or a credential changes, and from a periodic job (release times
  pass without any event).
  When the result differs it raises `seq` and sends `reconcile`.
  A session that has an
  order keeps the subscription it runs on while that stays eligible: it is moved only when its access must change,
  never because another subscription has more free quota now.
  The same holds between the kinds: a running session
  keeps the access it runs on while the owner's preference names it, the crossing rules allow it and it is free -
  it is never moved back because an access before it in the order is free again (ADR-081 §4: no flapping); a
  session that waits takes any free access.
  A deferral holds for new placements only and moves nobody but the session that was refused: whatever
  decides again for a session on a deferred subscription - also the periodic job, which looks at it every 60 s -
  keeps it there, with or without another candidate.
  A live session whose order names no access and no wait is
  decided again as well: its order is no placement and names no access, so no limit and no reading of an access
  leads to it - the periodic job looks at every such session in each pass, and a stored record and a reading of an
  access ask for those of the organizations that access may serve.
- **What the runner does with a new order.**
  Same kind: it provisions the ordered entry in place (the gateway
  renewal, the model stays).
  Another kind: interrupt, suspend and resume as today (ADR-081 §4 point 2).
  None with a
  `wait`: it withdraws the access and pauses the session with the hub's `wait`.
  An order that ends an access is
  executed at once: the gateway never keeps the token of a subscription the order no longer names (ADR-788 §4).
- **A running child session.**
  Nothing interrupts, suspends and resumes a child session for its access: its turn
  ends on the provider's refusal and the platform continues it (ADR-081 §4).
  So the two sides divide the work by
  the **upstream of its gateway**: the owner's own subscription, the own API key and the organization's
  subscriptions go to one upstream, DFX platform access to another (`agent_hub.models.access.GATEWAY`,
  `agent_runner.model.gateways.IN_PLACE`).
  *Hub:* a child that runs - its runner reported the access kind of its
  gateway, `hub.session.model_access` - is never ordered onto a kind of another upstream; a step of another
  upstream does not serve it.
  With nothing free on its upstream it gets an order without an access and with a
  `wait` until the earliest release there, and its runner aligns its continuation with that wait; it gets no access
  at all (`model_access_unavailable`) only when nothing on its upstream has a release either.
  Amended 2026-12-15 (section 6, "Amendment 2026-12-15"): a subscription held for a time nobody knows has the time of its next try as its release, so such a running child waits until then and gets no access only when nothing on its upstream serves it at all.
  A child that has not
  started is ordered onto any kind, as before.
  *Runner:* an order for another kind of the same upstream is
  provisioned into the running gateway in place, after the runner's own check, and the model stays - as an order
  of the same kind is; while the order waits the gateway keeps what it holds, because the continuation runs on it;
  and the runner withdraws a child's access only for an order it cannot carry out in place - none and no wait, a
  failed check of its own, or a kind of another upstream arriving all the same -, never keeping the former token
  silently.
  Before this decision a child stayed on its access and was continued there; it still does, and it is
  no longer ended because another kind is free.
- **What the hub writes.**
  The audit `session.model_switched`, the wait of the session in the existing columns
  `hub.session.wait_until`, `dfx_choice` and `wait_at` (so the web client and the derivation of the task's attention
  stay as they are) and the reasons (section 8).
- **The continuation sentence.**
  Prompts are sealed, so the hub cannot write them.
  The runner renders the fixed
  sentence of ADR-081 §5 from the fields of the order and nothing else; it keeps the acting person of the interrupted
  turn as today.
- **Not part of this decision:** the continuation of a turn a rate limit ended (`model.retry`).
  It continues on the
  same access and ranks nothing.
  Amended 2026-12-31: a newer order releases the time the provider named on the former access, also for a suspended session (`agent_runner.model.fallback`, `agent_runner.model.retry.align`), so the turn goes on at once on the new access.
  A subagent whose newer order itself waits goes on at the end of that order's wait.
  A refusal whose order the runner did not know is bound to the first order it sees afterwards, and the next newer one releases it.

### 7. Roll-out: the hub first, never more than released

As ADR-788 §5: a hub and a runner of different versions never use more than is released.

- **Old runner, new hub.**
  The runner ignores `access` and keeps choosing among rows already bounded by `orgs` - never
  more than released.
  The hub records its decision as "not applied (runner without the feature)" and does not count
  it as a placement.
  When that runner later announces the feature, the hub decides again for its live sessions, and
  each keeps the access it actually runs on - the kind it reported (`session.model_access`) and the subscription
  that served its latest request -, never the hub's own order that no runner carried out; it counts as a start in
  flight since it started (`access.adopt`).
- **New runner, old hub** (no `access`, `subscriptions.api` below 6).
  The runner has no choice logic any more, so it
  starts no session on a model access: the session fails or waits with the visible reason `access_order_missing`.
  Sessions that already run keep what they hold.
- **No silent fallback anywhere.**
  Where the rule cannot be applied - no candidate, no source of a figure, a missing
  order - the session fails or waits loudly, with a reason people see.

### 8. Log and visibility

- **One central log.**
  Every decision is a row of an append-only table (never deleted, [E-66](../KONZEPT.md#e-66)):
  the session, the trigger, every candidate with its key, whether it was eligible or the reason it was not, its free
  figure, the `measured_at` of that figure, the placements counted and its rank, and the chosen one.
  Each decision
  also writes the log line `access.chosen`, like `scheduler.placed` of the placement
  ([ADR-626](626-placement-follows-cpu-load.md) §2).
- **On the session.**
  People see why a session runs on its subscription: in the existing object `subscriptions` of
  `GET /v1/sessions/{session}` (no new endpoint), on the session's page of the web client, which already shows the
  subscriptions that served the session, and in `agent-platform session show` - with the same figure as "My
  subscriptions".
- **One place** ([E-61](../KONZEPT.md#e-61), `web/tests/ui/one-place.test.tsx`).
  No second view of the list of
  subscriptions is created.
  The session shows only the reason with the figure of the chosen subscription and at most
  a link to "My subscriptions"; the check gets that link in the same change.

### 9. Security

- **The hub stays blind.**
  It decides on metadata only - IDs, figures, states, releases - and opens no credential
  ([ADR-003](003-zero-knowledge-hub.md)).
- **The runner's guard gets stricter, not weaker.**
  The runner opens the ordered records and, only to
  check their sealed use while a gateway may hold their token, the records its live sessions are bound to or hold
  as their installed holder - no other listed record -, and it uses a record only after its own check of the sealed use (section 5).
  So no order can make a runner use more than the sealed use allows: a hub that
  orders a subscription for an organization its owner did not release is refused by the runner.
  A hub can hide a
  subscription or order a worse one; it cannot widen a use (ADR-090 §3, unchanged).
- **The central model relay** (ADR-538 §3) "picks the access" in that decision's words.
  Amended: the hub decides, and
  the relay of package P3 will execute the hub's order as the runner does until then.
- **Devices of an organization** (D-538-1).
  The decision moves no credential and no key, so it applies to them as
  well.
  This is the simplest reading; it is open decision (e) of section 13.

### 10. What is removed from `src/agent_runner`

- `model/operator.py`: `Pool.choose`, `base`, `load`, `measure`, `skipped`, `observe`, the constants `START_SHARE` and
  `LIVE_SHARE`, and `pick`, `peek`, `used_up`, `held`;
- `model/access.py`: the walk - `plan`, `_steps`, `walk`, `Walk`, `_offered`, `refusal`, `_audit`, `hold` - and
  `model/selection.py` `order`;
- `model/gateways.py`: the choice inside `operator_target`, and `_moved`;
- the deciding parts of `model/fallback.py`, `model/exhaustion.py`, `model/limits.py` and `model/revocation.py`;
- `model/policy.py`: `kin`, `preference`, `task_model`, `settings`;
- `model/hosted.py`: `pool_org_of` (with `pool_org` and `org_for`);
- `subagents/controller.py`: the stand-ins of `child_desired`, and `model_refusal`.

The quota polls of the runner keep measuring and reporting until package P2 of ADR-538 moves them; their side
effects that decide (`limits.apply`, the marks) move to the hub with step 2.
The read of an access at once after
a `429` is such a measurement and stays as well (`quota/after_limit.py`): it brings the next poll of that access
forward, with the limits the read had before (one per access per 60 s, the wait the usage endpoint demands after
its own `429`, repeated until answered or 900 s passed), and the poll sends its `quota` item.
The architecture test allows this module by name and holds it to measurement: it imports the access keys only,
writes no outbox item itself and holds no SQL.
Amended 2026-12-14 (guest change OWN-REFUSAL): the gateway's own `429` of the daily budget (`gateway_refusal`) is no limit of the provider and brings no read forward.

An architecture test, `tests/platform/test_runner_decides_nothing.py`, in the style of
`tests/platform/test_text_only.py` and the import-boundary tests, fails when one of these names or a ranking over
subscriptions is added to `src/agent_runner` again.
(Removed with step 5 of section 14, which lists what went with
them and what stays as execution.)

### 11. Other open work

- **The binding of a session to one provider family and one model**
  ([ADR-791](791-one-model-and-provider-family-per-session.md), pull request #791; built 2026-12-09).
  ADR-791 bound a
  session at the runner's first resolution and kept it inside its family in the runner's walk.
  The walk is the hub's
  now, so:
  - *the decision respects the binding* (`agent_hub.models.access`): it reads the binding (`Facts.family` - the
    session's own, else that of the session it continues, `failover_of`, else, for a child session nobody chose a
    model for, its parent's; a successor is created with `failover_of` in its row,
    `agent_hub.sessions.lifecycle.Continues`, because the decision is made in the transaction that places it and a
    mark written afterwards would leave it unbound), walks only the steps of that family (`plan`, `Reader.serves`:
    those of the owner's preference, else every step of the family in the order of `auto`) and decides for the bound
    model as a required
    model (`DECIDED_MODEL`; the family's default when the session is bound to none).
    The candidates are those of the
    bound family only.
    A session whose family has nothing free waits for the earliest release there - a child session
    fails `model_quota_exhausted` as every child - and is never offered the other family (`dfx_choice` false): the
    owner's setting and the task's consent cross cost classes, never families;
  - *the hub sets the binding with its decision* (`bind`): the first order with an access for a runner that carries
    it out binds the session to the family of that access and to the model it runs there - the decided model when the
    catalog allows it for the access kind, else the default of the kind -, in `hub.session.bound_family` and
    `bound_model_id`, which never change.
    An order without an access and an order for a runner that chooses itself
    bind nothing; such a runner's first transition that reports a model access binds, as ADR-791 built it.
    A first
    order that waits names an access and binds as well: it offers the choice of a DFX access (`dfx_choice`) only when
    a barred DFX access of the family it binds to would serve - the organization's subscriptions for a wait on an own
    access -, never for DFX platform access alone, which the bound session could not take (`order_of` with `binds`,
    `Outcome.offers`).
    A session
    whose first order the runner's check refused stays in the family of that order: the hub orders the next access of
    the family, and without one the session fails and the task's next session starts unbound;
  - *the runner executes and checks*: it reads a bound session with the model of its binding as its required model
    (`sessions.desired.parse`), keeps the hub's binding with the session (`model.access.remember`), refuses an
    ordered access of another family (`model.access.serves`) and ends a session served across families with
    `model_not_allowed` (ADR-791 §5, `model.gateways.misbound`).
    It binds nothing and holds no walk; the architecture
    test of section 10 stays as it is;
  - the rule of section 6 that a running child session is never ordered onto another upstream follows from the
    binding as well: the two families are the two upstreams.
- The retry after a rate limit (pull request #787) keeps its mechanics; a pause it ends is released by the hub's
  order.

### 12. What this decision amends

- Decision: [ADR-052](052-operator-subscriptions.md)
  - Part: §4, §6
  - Before: the runner selects the pool and the file, and holds refusals against files
  - Now: the hub selects and holds them (sections 2, 3, 6)
- Decision: [ADR-081](081-model-access-fallback-and-dfx-access-on-own-hardware.md)
  - Part: §2 to §5
  - Before: exhaustion, order, estimate, moves, pauses and waits are decided on the runner
  - Now: decided in the hub with the same rules and values; the estimate is replaced by the rule of [KONZEPT E-73](../KONZEPT.md#e-73) (sections 3, 4, 6)
- Decision: [ADR-090](090-every-subscription-logged-in-centrally.md)
  - Part: §3
  - Before: the runner opens every listed record and chooses within the pool
  - Now: it opens the ordered records and, only to check their sealed use while a gateway may hold their token, the records its live sessions are bound to or hold as their installed holder - no other listed record; its check of the sealed use stays (section 5)
- Decision: [ADR-091](091-subscriptions-at-a-glance.md)
  - Part: §3b
  - Before: "nothing decided on the summary": the card `quota_choice` comes from the runner's own limit, and the pool chooses among its entries itself
  - Now: the hub decides on the figure of the page and writes the wait and `dfx_choice` itself; no runner limit, no pool choice (sections 3, 6)
- Decision: [ADR-092](092-full-subscription-login-and-renewal-on-the-device.md)
  - Part: §5
  - Before: the runner blocks a refused file, moves the session to another file of the pool, leaves a subscription that does not cover the model out of the pool's choice and writes the audit row `renewed`
  - Now: the runner reports the refusal; the hub keeps the block and the refused model, orders the next access and writes the row; the runner renews only the ordered access (sections 3, 6)
- Decision: [ADR-538](538-a-runner-is-only-hardware.md)
  - Part: §3
  - Before: the central relay picks the access
  - Now: the hub decides, the relay executes (section 9)
- Decision: [ADR-641](641-choose-the-model-of-every-task.md)
  - Part: §2, §6
  - Before: the runner resolves the access of a required model and checks the week of its family
  - Now: the hub does, with `quotas.subscription_state` (sections 2, 3)
- Decision: [ADR-703](703-subscriptions-my-tasks-may-use.md)
  - Part: §1
  - Before: "the user's model access setting decides the order", applied by the runner
  - Now: applied by the hub (section 2)
- Decision: [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md)
  - Part: §1, §3, §4, §5
  - Before: the placement on a released subscription, and the move when a release ends, happen on the runner
  - Now: the hub places and orders the move; the runner's check and "never keeps the token" stay (sections 5, 6, 7)
- Decision: [ADR-791](791-one-model-and-provider-family-per-session.md)
  - Part: §2, §3, §4
  - Before: the runner binds a session at its first resolution, its walk keeps the session in its family, and a child takes its parent's binding on the runner
  - Now: the hub sets the binding with its decision and decides inside the bound family, also for a child; the runner executes the binding and keeps its checks of §5 (section 11)
- Decision: [ADR-775](775-production-logs-through-the-hub.md)
  - Part: §3
  - Before: after a read of production logs the runner's walk leaves the platform step out and claims a start there at the hub
  - Now: the hub's decision leaves DFX access out for such a task (`walk` with `logs`, `LOGS_READ`) and gives no access with `model_quota_exhausted` when nothing else serves; the runner's check of an ordered start or resume on DFX access refuses the order (`access_refused` `logs_read`, which keeps no limit) and makes the claim (section 5)

Each of these decisions carries a dated note that points here.
Specifications, contracts and docstrings change with
the step that changes the code (section 14).
All six steps are built, so the open deviation this decision had in
[KONZEPT part D](../KONZEPT.md#d-offen) is closed.

### 13. Open decisions for the owner

Each is applied in its simplest reading until the owner decides otherwise.

- a
  - Question: Does "most free" also hold across the kinds (own subscription, API key, the organization's subscriptions, DFX access)?
  - Applied: Decided by the owner on 2026-12-16 for the subscriptions: the owner's own subscription and the organization's compete by the same figure wherever the crossing rules let the session reach both (amendment of section 6).
    The order between the other kinds is a rule of cost and consent, and an API key and DFX access have no quota percentage.
- b
  - Question: Which figure for a Fable session?
  - Applied: The Fable variant of the figure.
- c
  - Question: How are starts in flight counted?
  - Applied: by the rule of [KONZEPT E-73](../KONZEPT.md#e-73), which replaced the earlier answers on 2026-12-31.
- d
  - Question: A subscription without a reading?
  - Applied: Ranks last; it is not excluded.
- e
  - Question: Devices of an organization (D-538-1)?
  - Applied: Included: the decision moves no credential.
- f
  - Question: A new runner towards an old hub?
  - Applied: Starts no session on a model access and says so.
- g
  - Question: Should the room of the subscriptions influence the choice of the device (token files existed per device until 2026-12-27)?
  - Applied: No. The device is chosen as before.
- h
  - Question: Should the hub order a quota read on demand?
  - Applied: Not yet: the hub orders no read.
    The runner still reads at once after a `429`, as measurement: the device that measures the access brings the next poll of that access forward (at most once per access per 60 s, never before the wait the usage endpoint demanded after its own `429`, repeated until answered or 900 s passed).
    It sends the reading with the items of the polls (`quota`).
    It marks nothing; the hub decides on the reading it is sent and on the observations.
    Amended 2026-12-14 (guest change OWN-REFUSAL): the gateway's own `429` of the daily budget (`gateway_refusal`) brings no read forward.
- i
  - Question: Should the hub decide again at the moment a session resumes or continues?
  - Applied: Not built: a resume and a continuation provision the session's current order and do not ask the hub.
    The hub keeps that order current for every live session, suspended ones included, with the occasions of section 6 and its job every 60 s, so the order a resume finds follows the facts the hub holds.
    A decision at the resume itself would make every resume wait for the hub's answer.

### 14. Implementation steps

1. Hub: `decide`, its tables and the log; no behaviour of a runner changes.
   The model picker takes the order of the
   kinds and the crossing rules from the same implementation (`access.plan`, `access.barred`).
   Every order is
   recorded as not applied, so none counts as a placement yet (section 7).
   The limits of step 2 reach the choice as
   an input (`marks`) that no caller fills yet: until then a token file's block, deferral and exhaustion come from its
   device's snapshot, and the reasons `refuses_model` and `runner_refused` are never given.
   The callers of the
   placement get no configuration: `decide_placed` reads what `agent_hub.scheduler.settings` bound (the platform root
   key and the model catalog).
2. Observations and `hub.access_limit`; the states of the model picker on the central limits.
   Built: the outbox
   item `access_observation` with its contract (`contracts/changes/ADR-818.md`; no runner sends it before step 3),
   `hub.access_observation` (the append-only record of the facts) and `hub.access_limit`
   (`agent_hub.models.limits`, hub migration `20261210100510_access_limits`), the rules of section 6, and one state for every
   reader: the decision, "My subscriptions" (list, summary, the samples of the course) and the model picker read the
   central limits through the same functions (`quotas.further_usage`, `own_release`, `operator_files`).
   A token file
   also keeps the state its device reports until the runner's own marks are removed (step 5).
   The hub decides again
   (`access.decide_again`; after the commit of the outbox push, in a transaction of its own that locks the task
   rows before the lock of the audit chain, `occasions.reported`) for the live sessions whose order a runner carried out when an observation limits their access
   and when a reading shows it used up or ends a limit, and for the sessions that wait on an access at every reading
   of it; the new order is recorded and stays not applied until step 3.
   The other occasions of section 6 (a release
   that changes, a setting, a consent, a credential, the periodic job) and `reconcile` come with steps 3 and 4.
   The
   reason `runner_refused` is read from `hub.access_limit` (per device) and written from step 3 on.
   Stored samples of the course keep the state they were stored with: the figure's formula is unchanged, no central
   limit existed before this step, so both rules give an old sample the same state.
3. Protocol: the access order, `child_access`, the feature, `subscriptions.api` 6; the runner obeys and checks.
   Built.
   **Hub:** `sessions[].access` of `GET /v1/device/state` and `child_access` of the registration answer of
   `subagent.request` (`access.orders`; `child_access` only for a device that announced `model.access_order`),
   `subscriptions.api` 6; an order for a device that announced the feature is recorded as applied and counts as a
   placement, any other as not applied (`access.applies`); when a device announces the feature for the first time
   the hub decides again for its live sessions (`access.adopt`, trigger `runner`), so their orders count from then
   on; a child's decision uses the model its request asked for, or the one the hub put in its place (`child_model`
   of the registration, `hub.session.requested_model`, a required model; section 5, amendment of 2026-12-23); the
   outbox item `access_refused {session_id, seq, reason}`
   makes a limit `runner_refused` for the access on that device for 300 s - for a record only while its version is
   the refused one; an own API key and the platform key of a platform device are kept under `apikey:<owner>` and
   `platform:<device>`, and for a session whose task is pinned to a further program's family (ADR-1027) its own
   subscription under `own:<family>:<owner>` and its own API key under `apikey:<family>:<owner>`, apart from the
   first program's `own:<owner>` and `apikey:<owner>` (`limits.own_key`, `limits.own_api_key`; amendment 2026-12-15);
   a refusal for production logs, `logs_read`, keeps none - and an immediate re-decision for
   that session (`limits.refuse`, then `occasions.reported`, trigger `refusal`); every
   order the hub changes from an outbox item is announced with the hint `reconcile {}`.
   Amendment of 2026-12-23 (second review of #2229, L1): a refusal `model_not_served` keeps its `runner_refused` limit for the refused session alone (`limits.refuses`), because the device's catalog lacks that session's model, not the credential; every other session on the device keeps the access.
   When the refused access was its only one, a new main session ends its start with `model_access_unavailable`, and a new child gets the waiting order with `model_quota_exhausted` (`agent_hub.models.access.order_of`).
   Hub migration
   `20261210100511_access_orders`, runner migration `20261210100508_access_refused_item`.
   A further subscription the hub limits before
   any reading of it shows that state on "My subscriptions" as well (`quotas.further_state`): page and decision read
   one state.
   **Runner** (`agent_runner.model.orders`, `model.ordered`): towards a hub with `subscriptions.api >= 6`
   a start, a resume and a continuation provision exactly the ordered access after the runner's own check
   (`ordered.provide`), besides the ordered records only those its live sessions are bound to or hold as their
   installed holder are opened, to check their sealed use while a gateway may hold their token
   (`operator.refresh_shared`, `operator._installed`), a failed check provisions
   nothing and reports `access_refused` - the session then takes the hub's next order for up to 90 s (longer than
   the period of the job `models.access_review`, which makes a decision that failed after the push), at most three
   orders; a start passes that time in the session's own task, a resume answers `retry` and is tried again with the
   next run, never waiting inside a reconcile step (`ordered.attempt`) -, a session without an order gets no access (new session failure reason `access_order_missing`), an
   order with a wait starts a main session on the named access with the hub's `until` and `dfx_choice`.
   A running
   session follows its order: the same kind is provisioned in place (`gateways.ordered_target`), another kind is
   suspended and resumed (`model.fallback`, sentence `ORDERED`), an order without an access and an ordered access the
   check refuses are withdrawn at once.
   The gateway's observations go to the hub as `access_observation`
   (`orders.observed`); the pool and `model.exhaustion` mark nothing, and no session is moved to another entry by
   this device.
   **Not yet, and where:** towards a hub with `subscriptions.api` below 6 the runner still resolves the
   access itself with the former code - the rule of section 7 for an old hub lands with the removal of that code in
   step 5, so a runner released before its hub starts sessions as before.
   (What step 3 still left to the runner -
   the former access and its release time of an order, the other occasions of section 6, the audit and the wait -
   is built with step 4.)
4. Moves, waits and pauses decided centrally.
   Built.
   **Hub:** the occasions of section 6 beyond the runner's
   reports (`agent_hub.models.occasions`): the owner's access settings (`PUT /v1/me/settings`: preference, model,
   crossing rules), the task's consent and the task's model, a stored or removed credential record of a model
   access (the routes of own records and of further subscriptions, by a browser or a device) - for a further
   subscription that write is also the change of its release, because the use is sealed in the record -, and the
   job `models.access_review` every 60 s for the sessions whose wait has ended and for the live sessions on a
   subscription of the organization (a release also ends by a membership, the platform log or a device's key
   eligibility, which no single write announces), and for the live sessions whose order names an access with a
   limit that holds and is not older than the order (`limits.undecided`): the decision that follows a reported
   observation or refusal is made after its push and may fail, and for a session on an own subscription, an own API
   key or DFX access nothing else would make it.
   Amended 2027-01-02 by #5736: of the subagents that rest on their access without a wait, each pass looks at one of each group with the same owner, organization, device and access, and at the whole group when the order of that one would change.
   Such an access ends for the whole group at once, so its end is found within 60 s as before; each of these subagents is looked at within 15 minutes, and every 60 s once it works.
   A stored further subscription asks of these subagents only those on that record.
   The job first looks at each session without any lock
   (`access.changes`) and decides under the locks only for a session whose order would change, with the platform
   log verified once per pass - most sessions keep their order, and a pass must not hold up the placements.
   A
   decision made again locks the task rows first, in one order.
   With a new order for a runner that obeys the hub writes (`agent_hub.models.moves`) the wait of a main session
   in `hub.session.wait_until`, `dfx_choice` and `wait_at` (set at the placement as well, cleared by the next
   order without a wait; a decision made again sends the `session` frame and derives the task), the audit
   `session.model_switched` with the notification of the task's owner when the order names another access label -
   cause `exhausted` with the release time, `unusable` or `released` -, and `cause.former {access, why, until}` of
   the order.
   A running session keeps the access it runs on (section 6).
   The own subscription's `401`/`403` and
   the wait on a refused model are decided as section 6 says; the rows `renewed` (a stored own subscription ends
   its block for a live session that kept its order; another subscription of the organization takes a session
   whose model the former did not cover) and `model_unavailable` (no subscription covers the model: the session
   waits) are the hub's as well.
   No migration: the columns and the audit action existed.
   **Runner:** the
   continuation sentence is rendered from `cause.former` (`model.orders.Order.former`, `why`, `former_until`;
   `model.fallback`): `SWITCHED` with the hub's release time, `REMOVED` for `why` `removed`, else `ORDERED`; the
   person of the interrupted turn is kept as before.
   Towards a hub with `subscriptions.api >= 6` it sends no
   model-quota `session_wait` and no `session.model_switched`, and a main session whose access the provider refused
   follows an order for another access instead of waiting for a renewal in place.
   Towards a hub with
   `subscriptions.api` below 6 all of it is unchanged.
   **Not yet, and where:** the renewal in place of a refused
   own subscription and its sentence (`model.revocation`, `RENEWED`, `MODEL_SERVED`) still run on the runner as
   the execution of the hub's unchanged order, and are removed or moved with the deciding parts of
   `model.revocation` in step 5; a session whose own record was removed is still withdrawn by the runner's cache
   listener before the hub's order arrives (step 5); a resume does not ask the hub for a new decision - it
   provisions the current order.
5. The runner's logic removed, the architecture test, the rule for an old hub.
   Built.
   **Removed from
   `src/agent_runner`:** everything section 10 lists, and what only served it - the module `model/exhaustion.py`
   (the streaks and the marks; its read of the quota at once after a `429` stays as measurement in
   `quota/after_limit.py`, which brings the poll of that access forward and marks nothing), the pool's marks and their constants (`DEFER_S`, `GRACE_S`,
   `LIMIT_S`, `observed`, `attach`, `keep_blocks`), the limits of `model/limits.py` (`Limit`, `load`, `mark`,
   `release`, `prune`, `apply`, the methods of `Limits` that kept a mark), `access.decide`, `resolve` and the steps
   of the walk, `selection.AUTO_ORDER`, `gateways.required_week`, `policy.Settings`, `pauses.report` and the
   model-quota `session_wait`, and the runner's audit `session.model_switched`.
   What is left of those modules
   executes: `model.ordered` and `model.gateways` provision the ordered access after the runner's check,
   `model.fallback` pauses, resumes and continues as the order says, `model.revocation` keeps which session's last
   request was refused so that its prompts wait, `model.limits` names the access keys and keeps the latest reading
   of each token file for the report, and the pool reads and checks its entries (`usable` or `ignored`, nothing
   else).
   **The rule for an old hub** (section 7): towards `subscriptions.api` below 6, and for a session whose
   entry carries no `access`, the runner starts, resumes and continues no session on a model access - it fails with
   `access_order_missing` - and a session that already runs keeps what its gateway holds.
   **The renewal in place**
   of a refused own subscription and the sentences `RENEWED` and `MODEL_SERVED` stay as the execution of the hub's
   order: the runner renews the provisioning of the ordered access and never another one, and settles the refusal as
   soon as the order names another access, a wait or none.
   **A removed own record:** the runner withdraws the token
   of a record its owner removed from the gateway at once - a removed credential is never kept, which is a security
   property of the device and no choice - and picks no replacement; what the session runs on next is the hub's
   order.
   **Runner tables:** `runner.access_limit` is neither read nor written any more; `runner.operator_binding`
   and `runner.model_pause` record what was carried out.
   No row and no table of the runner is deleted in this step:
   that is the strip of ADR-538 section 6.
   **Protocol forms:** the runner no longer produces `limited` of the
   `quota` item, the states `exhausted`, `blocked` and `deferred` and the times `limited_at` and `until` of
   `operator_quota`, the model-quota `session_wait` and the audit `session.model_switched`.
   The contracts keep
   them, because the hub still takes them from a runner before this decision (section 7, old runner and new hub);
   no form is removed from a contract here, so no fixture of a refused old form is added.
   The textfile metric
   `agent_runner_operator_subscription_files` had the states `usable` and `ignored` only; it ended with the token files on 2026-12-27.
   **The architecture test**
   `tests/platform/test_runner_decides_nothing.py` fails on each removed name, on the removed module and on a
   function anywhere in `src/agent_runner` that ranks subscriptions, entries, readings or access kinds or names
   itself a choice; what only orders a report, and what other areas order that is no model access, is listed with
   its reason, and a planted choice - also one in `sessions/start.py` - proves the scan.
   The module that measures
   after a `429` is allowed by name with its reason and held to measurement (section 10).
   Amended 2026-12-14 (guest change OWN-REFUSAL): `quota/after_limit.py` brings a quota read forward only after a `429` of the provider, never after the gateway's own `429` of the daily budget (`gateway_refusal`).
   **Not yet, and where:** a resume does not ask the hub for a new decision - it provisions the current order; the
   explanation on the session and the remaining documents are step 6.
6. The explanation in the web client and the agent tool; specifications, contracts and documents.
   Built.
   **Hub** (`agent_hub.models.explain`): `subscriptions.decision` of `GET /v1/sessions/{session}` - no new endpoint,
   the right stays `task:read` - is the newest row of the session in `hub.access_decision`: the ordered access, the
   chosen subscription with the figure "net free" the decision was made with (`figure.free_percent` of
   `GET /v1/me/subscriptions/summary`), the placements counted and its rank, the trigger and the time, the wait and
   the reason, and every other candidate with its figure or the reason it was excluded.
   `most_free` is the hub's
   statement that the session runs on the chosen one and no eligible candidate ranked before it - false for a
   session that keeps its subscription while another became freer (section 6) and for a session that waits on a
   used-up one -, so no client compares figures (E-58).
   A subscription
   carries its name only where the pages show it to the reader: the record ID of a further subscription that is the
   reader's own or that the list of "My subscriptions" shows the reader (ADR-703, ADR-788), the label of a token
   file for an active member of the session's organization while the platform log grants it the operator's
   subscriptions (ADR-081 section 6); any other one is listed without a name, with its source and figures.
   Never an
   owner or a sealed name.
   **Web client** (`SessionAccess.tsx`): one line on the session's page below the
   subscriptions that served it - "Runs on <name> – 72.5% free, other sessions counted: 2.", what decided, the
   sentences of a kept subscription, an own access, DFX access, a wait and no access, the count of the other
   candidates and a link to "My subscriptions"; no second list (section 8, `one-place.test.tsx`).
   **Agent tool**:
   `agent-platform session show` carries the same in `subscriptions.decision` with `text`, the same line, and the
   figure as `subscriptions summary` writes it (`net_free`, `net_free_percent`).
   **Documents:** 03-api.md, 06-web.md,
   11-agent-access.md and the contract change note describe the new field; the forms only a runner before this
   decision sends (the model-quota `session_wait`, the runner's audit item `session.model_switched`, `limited` of
   `quota`, the limit states of `operator_quota`) are described as accepted for compatibility, not as current
   (section 7).
   The rule [E-73](../KONZEPT.md#e-73) is built; its open deviation in
   [KONZEPT part D](../KONZEPT.md#d-offen) is closed.
   **What stays open, and
   where:** the rows of `runner.access_limit` go with the strip of ADR-538 section 6 (rule E-62); a resume
   provisions the current order without asking the hub for a new decision (section 1; open decision (i) of
   section 13); the open decisions of section 13 are
   applied in their simplest reading until the owner decides.

The migrations these steps need (a table of decisions, a table of limits) are named by their purpose here and take
their number when they merge.

## Consequences

- A session takes the subscription the rule of [KONZEPT E-73](../KONZEPT.md#e-73) names, across all devices and sources.
- Two devices no longer fill the same subscription at once without knowing of each other.
- Why a session runs where it runs is recorded centrally and shown on the session.
- A runner device loses its largest piece of logic; what it still does for model access is to execute and to check.
- A decision needs the hub.
  A runner that cannot reach the hub starts no session on a model access; it could not
  start one before either, because the start itself comes from the hub.
- The hub's table of decisions grows with every decision and is never pruned ([E-66](../KONZEPT.md#e-66)).
- The state "My subscriptions" shows for a subscription and the state the decision uses must be the same state.
  With
  step 2 the page's state of every subscription reads the central limits, as the own subscription's already does
  (`hub.quota_limit`).

## Alternatives considered

- **Keep the choice on the runner and send it the central figure.**
  The logic would stay on the device, against the
  owner's rule, and simultaneous starts on two devices would still not see each other.
- **A new figure for the choice** (for example the fullest window only, as the runner's estimate).
  It would be a
  second figure next to the one people see ([E-58](../KONZEPT.md#e-58)); nobody could check a decision against the
  page.
- **Let the hub open the records to check them.**
  The hub is blind; the check of the sealed use belongs to the party
  that holds the key.
- **Let the runner take the next entry when its check refuses the ordered one.**
  That is a choice on the device, and
  a silent one.
  It reports the refusal instead, and the hub decides again.
- **"Most free" across all kinds.**
  It would move sessions from a person's own subscription to paid DFX access
  without their consent (ADR-081 §1).
  Left to the owner (section 13 a).
