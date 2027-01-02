# ADR-062: Usage billing with prepaid credit (ideas 45–47)

Status: Accepted (2026-11-23)
Amended by [ADR-1085](1085-vm-sizes-are-cpu-packages.md) (2026-12-14, rule E-84): a price list may price runtime per package and hour (`runtime.per_package_hour`, packages = the cores of the VM; the dedicated Mac at `mac_packages` × `per_package_hour`, the price of 12 packages); lists priced per size name stay valid for stored history; the list of 2026-12-14 is not in force.
Amended by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (2027-01-02, rule [E-109](../KONZEPT.md#e-109)): section 6: the credit pause no longer suspends a main session.
The session is ended with its final archive, and the hub orders the continuation once the organization is no longer exhausted (step 9 of ADR-5806).

- [KONZEPT](../KONZEPT.md): [Idee 45](../KONZEPT.md#k-idee-45), [Idee 46](../KONZEPT.md#k-idee-46), [Idee 47](../KONZEPT.md#k-idee-47), [§16](../KONZEPT.md#k-16)
- Deviates from DESIGN.md: no
- Summary: Usage billing with prepaid credit: DFX tokens and DFX VM runtime charged by a versioned price list in USD, credit per organization set by the operator, controlled stop by suspend, CHF equivalent of every booking for the books (owner's decisions 15, 18, 19)

## Context
- The complete concept (ideas 45–47, section 16) makes DFX model access and DFX execution time chargeable: tokens per
  model request, VM runtime to the second, also for subagents and temporary work VMs, paid only from prepaid credit.
  Fully own resources stay free and usable without credit.
  Running paid sessions are stopped in a controlled way when
  the credit is used up, stay resumable and continue after a credit.
- The owner decided on 2026-11-23: no payment method and no top-up in the interface; the operator sets the credit by
  hand (also directly in the database); prices are a fair market average chosen by the platform team; "we simply
  start" – the release must not stop any organization.
- What exists: the runner reports one `usage` outbox item per model request (tokens, `cost_micro_usd` by cost basis:
  OpenRouter's `usage.cost` for `platform`, list price for `api_key`, list price as an equivalent for
  `subscription`); the hub adds them to `usage_counter` (per session) and, for platform work, to `usage_daily`; the
  optional `PLATFORM_BUDGET_USD_PER_ORG_DAY` caps the daily OpenRouter spend of an organization (hub check H4 for
  `subagent.request`, runner refusal of new platform sessions, gateway 429; ADR-031, ADR-037, ADR-026).
  The web shows
  the per-session counters as the usage bar.
  Operator subscriptions (ADR-052) are reported as `subscription`, so the
  hub cannot tell them from a user's own subscription.
  Nothing measures VM runtime.

## Decision

### 1. What is charged (the four cases)
A **charge** is booked for exactly two things, each only when DFX provides it:
- **Tokens** of a model request that used **DFX model access**: the platform's OpenRouter key (`model_access =
  platform`) or an operator subscription (ADR-052).
  A user's own subscription or API key is never charged.
- **VM runtime** of a VM on a **platform device** (`device.kind = platform`, DFX hardware): the session VM of the
  workgroup and temporary work, test and browser VMs.
  An org device (own hardware) is never charged for runtime.

So own hardware + own access: nothing; DFX hardware + own access: runtime; own hardware + DFX access: tokens; both:
both.
The rule is evaluated per booking, not per organization.
**The hub decides**, not the reporting runner: tokens
are charged only for items of a platform device (today DFX model access exists only there: the platform key and the
operator subscriptions are refused on org devices, ADR-010, ADR-052), so the case "own hardware + DFX access" is
defined by the rule but cannot occur yet; it is charged by the same rule once DFX access reaches org devices.
An org
device can therefore neither cause nor avoid a charge.

### 2. Prices are configuration
- The **price list** is a JSON document (`docs/platform/spec/12-billing.md` §2) with `currency`, `valid_from`, token
  prices per million tokens **as purchase prices** per model plus a `default`, one **factor per DFX access kind**
  (`platform`, `operator`: price = purchase price × factor, so a provider's price change is one edited
  number) and runtime prices per hour per VM size (`session`, `standard`, `large`, `xlarge`, `default`).
- Versions are rows of the append-only table `hub.price_list` (version, `valid_from`, body).
  The operator adds one with
  `agent-hub billing price-list add --file F [--valid-from T]`; `valid_from` must not lie in the past (a change only
  prices future consumption).
  A booking uses the version in force at the **measurement time** (clamped to the hub's
  receive time) and stores its number (`price_version`), so every charge can be recomputed.
- Currency: **USD**, by the owner's decision 18 ("alles in agent immer in usd zu bepreisen"): prices, bookings,
  balances, limits, the interface, the APIs and the operator commands use USD only; no second currency and no
  conversion is shown anywhere to users.
  Amounts are integers in micro-USD (`bigint`); each booking is rounded once,
  half-even, to a micro-USD.
  A `runtime` item of several ticks is rounded once per tick and the amounts are added up (section 3).
- **No price list in force means nothing is charged and nothing is blocked** (the release starts this way).

### 3. Measuring
- **Tokens**: the runner's `usage` item gains three optional fields: `model` (the record's model), `access_origin`
  (AUD-04 W10: `own` - the user's own subscription or API key, free; `operator` - an operator subscription of DFX,
  ADR-052; `platform` - the platform's OpenRouter key; the hub reads it only from platform devices) and the measurement
  time `at`.
  Today the operator subscriptions report themselves to the hub as `subscription` like an own one; without
  the marker nothing they use would be charged.
  A hub that receives an item without the marker (an older runner) takes
  the session's `model_id`, its receive time and treats `model_access = platform` (or the provider cost basis) as
  `platform`, anything else as `own` - the operator case is then charged once the runner is updated.
- **Runtime**: a new outbox item `runtime` from platform-device runners: `{vm_id, vm_kind (session|work), size,
  session_id, from, to, runtime_ms}`.
  The runner's meter (table `runner.billing_meter`, one row per VM with the time
  measured through) runs every 5 s (a session that starts or stops between two ticks counts from or until the tick); it splits each interval of a **running** VM
  evenly (largest remainder, so the shares add up to the interval) between the sessions that hold it in that interval (states `agent_starting` … `idle`, `resuming`, `stopping`;
  never `suspended`); for a temporary work VM the requesting session gets all of it.
  A VM no session holds (warm pool,
  an idle VM before the idle stop) is not charged.
  Item and meter row are written in one transaction, so a crash
  never measures an interval twice and never loses one; a gap after a daemon restart is charged only while the VM
  still runs (otherwise the end is unknown and the gap is free) and is sent in pieces of at most one hour.
  **Combined items (2026-12-31):** the meter still measures every 5 s, but no longer sends an item per holder and tick, because every other report of the device waited behind them in the outbox.
  What a tick measured is kept in `runner.billing_item` and joins the item before it when only the interval differs: the same VM, bearer, person, capacity, class, booking and number of sessions that share the VM (`billing_item.sharers`), without a gap.
  The item keeps every tick it combines: `ticks` holds the length and the bearer's share of each, in milliseconds.
  The hub charges tick by tick, as if each had come as an item of its own: it divides a tick, never the item, where a price begins and where a Mac's minimum ends, rounds the amount of each tick, and adds the amounts up per price list version.
  So a combined item costs to the micro-USD what one item per tick costs.
  An item with sums alone could not: its ticks are not all of one length, and one rounding of the sum is not the sum of the roundings.
  An item without `ticks` is one tick: that of an older runner, a gap of up to an hour, or one interval alone.
  The CHF equivalent of a charge, which is shown and never debited, is still rounded once per stored charge, so it may differ by a few micro-CHF from that of separate items.
  Only a hub of `billing.api` 5 takes `ticks`.
  Towards an older one the runner combines nothing: it sends one item per tick, as before, and divides what it had already combined into its ticks.
  A combined item may already be in the outbox when the hub goes back to an older one.
  That hub must not refuse it alone: a resent item is answered `replayed` whether it was refused or charged, so after a lost answer nobody could tell whether the runtime still has to be sent.
  A push that holds a combined item therefore names what it needs (`needs`), and an older hub refuses the whole push without a receipt.
  The runner then asks for the hub's position.
  A combined item up to it was charged by the hub that took it, and is not sent in another form.
  The hub only compares it: the item goes alone with a second one under a number no outbox reaches, so the hub refuses the push and stores nothing of it, also when it was restored from a backup since it named its position.
  The refusal is `origin_seq_conflict` for another body, else `origin_seq_gap` with the hub's position in the same answer.
  One above it is divided: its first tick goes under its number, and the others follow as new items only once the hub acknowledged the first.
  Both hubs may run for a moment, so a push still under way may store the combined item behind that position.
  The first tick then meets another body under its number (`origin_seq_conflict`), none of the others was sent, and the item gets its combined body back: the runner asks which body the hub has, as after a power cut.
  The hub deletes the receipt of an item after an hour, except the one at its position, and then answers `replayed` whatever the body.
  A push therefore ends at a divided item, and the position in the answer `replayed` to the first tick decides: at the item, the hub has the first tick and the others follow; beyond it, the hub has the combined item and nothing follows.
  A position asked for after that answer proves nothing, because the hub may be restored in between.
  The runner keeps this in the item's row of the outbox, so neither a restart nor a long time without a connection changes anything.
  Should a power cut take the commit of a division although it was confirmed, the ticks are not charged twice: before a combined item in conflict gets another number, the runner asks in turn with its first tick and with itself, each only compared.
  `replayed` from a hub whose position is the item settles it, because that receipt is always there.
  Otherwise three answers in a row that agree decide, when at most 10 s lie between the start of each request and the answer to the next, the time a host sleeps included: three conflicts are a foreign item, and a conflict between two `replayed` proves the body that was `replayed`.
  After three conflicts, and after the one conflict of any other item, the same time holds for the hub's position, which the new number follows.
  No number of slower answers decides instead: the hub may have been restored between any two of them, and how many would be enough is a policy the runner must not have (ADR-820 section 3).
  The runner goes on asking until three come in time, and the alert on the outbox's backlog shows that it waits.
  A hub that is restored is taken to be away for longer than that, so a push that was still under way and is stored after the restore cannot make the runner give a charged item a new number.
  This holds for a restore before the decision: when the hub is restored to before the item only after the item got its new number, and then stores it from such a late push under the old one, it is charged twice.
  The same holds for a divided item whose first tick was acknowledged: when the hub is then restored to before the item and stores the combined one from such a late push, the other ticks, which follow as items of their own, are charged twice.
  A request held through the restore comes back late instead of failing, so an answer that comes too late, also the one with the hub's position, proves nothing.
  While only the hub's position is missing, the runner goes on asking as well.
  When all three are `replayed`, the receipt was deleted, and an item in conflict stops the outbox for an operator, so nothing is left out or charged twice unseen.
  Its age proves nothing: a hub whose clock was set forward for a while deletes the receipt of an item it charged minutes ago, so an item never gets a new number because a receipt is missing.
  The same holds for the other items stored by then, as far as the hub's position reaches: the log names all of them, and each one without a receipt counts as acknowledged.
  The runner settles them before it stops: each keeps its number, and only one under whose number the hub proves to have a foreign item moves, behind the position the hub had when the conflict was found.
  With it move the later items whose order counts and that the hub, by its position, does not have: reports behind a report, and the running time of Macs behind that of a Mac, whose first item starts a booking or its minimum time; all other running time and usage never moves with another item.
  The hub's position that ends this must come in time as well.
  Nothing behind that position is sent before the stop, except the steps of a start that go ahead of the outbox (ADR-048): they carry no running time, and the hub stores them under no number.
  So a hub that is not beyond it has no item under a second number, whatever commits the store lost, and after the stop this conflict changes no number any more; the table in `05-runner.md` §2.3 names every state.
  When the hub is restored to before that position in between, the items go again from there under their own numbers, and a number without an item gets an audit that names it as lost, a bounded part of them in one commit, so that no moved item ever takes it.
  Those that have to follow a moved item move as well instead: the hub is only asked about such an item before it may store it.
  When a push of a Mac's running time is still under way under the former number and reaches the restored hub right when it expects that number, that time is charged twice.
  When a power cut takes that commit after the operator cleared the stop and items were sent, the hub is beyond the position the store kept: then no item gets another number, each up to the hub's position counts as acknowledged, and the outbox stops again.
  An item not sent before that power cut, or written only after it, may stay uncharged then, which its name in the log tells.
  A store that loses also the commits from before the conflict was found, or any other repair of a conflict after the items were sent, gives them new numbers once more, and they are charged twice.
  The same holds when the hub is restored to before the stop's position after the stop, the items follow the restored position, and the store then loses that commit too.
  The running time behind an event may also be charged twice when a power cut takes the event's sealed bytes, or its wait for the key, from the store after the hub got the items behind it: when the event or a later item then meets a conflict that is repaired like a lost tail, all behind it get new numbers as well.
  Without a conflict only running time that goes under a number the hub does not have yet is charged again, which happens when a lost wait had given the items behind the event lower numbers.
  Where the store still has the items of an earlier conflict to settle, no running time among those moves because the event does, and running time behind them is charged again only when its number lies behind the hub's position at the moment they are settled, and the hub has it under a lower one.
  After such a loss running time written later may also stay uncharged without a line in the log: it gets a number the hub has given already, and the receipt of that one is gone.
  An item written after the stop is charged under the number it gets, however far ahead the hub is.
  When the hub is then restored to before that position, such an item follows the restored position; a push still under way under its former number that arrives after the hub reached that number again charges it twice, as after every other repaired conflict.
  The same questions follow when a conflict of several items is narrowed, also by a later process, and a combined one of them written less than half an hour ago is `replayed` without a receipt.
  The exception is an older item there or one of any other form, which the log names, and every item without a conflict the runner knows of: answered `replayed`, it counts as acknowledged, because a receipt may be gone for other reasons, such as an hour without a connection or a hub whose clock was wrong for a while.
  So an item stays uncharged when the hub has a foreign one under its number, the answer with that conflict was lost and the receipt was deleted before the next push.
  It also counts as acknowledged when only the item's first tick met a conflict: mostly that is the combined item of a push still under way, but a foreign item there leaves the ticks uncharged, because nothing tells the two apart once the receipt is gone.
  Ticks that were written and not yet pushed when such a commit is lost may stay uncharged, as nothing proves which of them the hub has.
  They are never charged twice, and the runner's log names the item, unless the store lost the division too and the hub has deleted the receipt.
  An item is written when it covers 120 s, and at the tick that does not continue it (another person, capacity, booking or number of sharers, a session that let go of the VM, a stopped VM, metering switched off).
  The tick that reaches a full UTC hour is an item of its own, so no combined item spans two hours or two days.
  The first interval of a dedicated Mac is written at once, because it starts a workgroup's booking.
  For a Mac metered before the update it is the first interval measured after it.
  One tick writes at most 10 items, the oldest first; the others keep growing or wait.
  The first intervals of Macs count among the 10 but never wait.
  The kept items, the written ones and the meter rows are one transaction.
  The order of the outbox is unchanged: an item takes its number when it is written, and no numbered item is combined, moved or passed, since the hub may already hold it and refuses another body under its number (`origin_seq_conflict`).
  The one exception is the division above, and it too gives no other item a new number.
  A backlog queued before the update therefore drains as it is.
  The hub learns of runtime up to about two minutes later than before, longer only while more than 10 items per tick are due; the stop of an organization without credit follows that much later.
  Measuring
  starts when the runner first sees billing active for the org (never earlier), so a release does not charge the past.
  Org devices send no `runtime` items and the hub
  ignores one from them (logged, no charge).
  Other areas add VM sources by the runner extension point
  `<area>/billing_vms.py:VMS` (the temporary work VMs of KOR-29; an addition to the table of ADR-027 §4).
  The meter
  rows are dropped while the hub does not bill, so switching billing on again never charges the time in between.
- **Exactly once**: both items go through the outbox (gapless `origin_seq`, receipts, ADR-030): the charge is inserted
  in the handler's transaction, a replay runs no handler.
  Each charge also carries the item's `(device_id,
  origin_seq)` as a unique key as a second line of defence.
  A `runtime` item is accepted for a session of an org the
  device serves (also after the session moved to another device), so late items of a moved session are not lost.
- **Version**: a `usage` item is priced by the version in force at its measurement time (`at`, clamped to the receive
  time), a runtime interval by the version in force while it ran.
  A tick that spans a `valid_from` is split there in proportion to time, and each part of the item is a charge of its own (`hub.charge.part` 0, 2, 4 and so on; the odd parts are the minimum charge of a Mac).
  What ran before the first version is free.
  Until 2026-12-31 the version at the end of the interval priced all of it, which was at most 5 s too much; an item covers about 120 s since then.
  Items of an older runner carry no time: their backlog is priced at the receive time.
  A
  reported time is never earlier than the session's creation (a backdated time cannot pick an older or no version).

### 4. Bookings and attribution
- `hub.charge`: one row per booking (org, workgroup, task, session, device, kind `tokens`|`runtime`, quantities,
  `amount_micro_usd`, `price_version`, measured `at`).
  Sums per task, session, workgroup and organization are read from
  it (indexes) and from `hub.charge_daily(org_id, day, wg_id, device_id, kind)` (one row per device like ADR-037, so
  pushes of different devices never lock the same row) for the dashboard history.
  Subagents are sessions of the task
  and are attributed like any session.
- The organization is the **cost bearer**: workgroups and tasks belong to exactly one organization, credentials and
  devices are assigned per organization, and the person who pays is the organization's operator contact.

### 5. Credit
- `hub.credit_account(org_id, balance_micro_usd, booked_micro_usd, updated_at)`.
  A push never locks it: each charge
  also inserts a row of `hub.charge_pending(charge_id, org_id, amount)`, and the job `billing.settle` (every 5 s, one
  short transaction per org) deletes the org's pending rows (kept in `hub.row_history` since rule [E-66](../KONZEPT.md#e-66)) and subtracts their sum from both columns in one `UPDATE …
  SET x = x - sum` (no hot row, no lock-order deadlock between devices, no lost update).
  The **balance** of an org is
  `balance_micro_usd − Σ pending`.
  The history is the append-only `hub.credit_entry` (kind `start`, `grant`, `set`,
  `manual`); consumption is read from `hub.charge`.
- **Operator command** (audited `credit.changed`, the reason in the history): `agent-hub billing credit (--org ID |
  --all-orgs) (--add USD | --set USD) --reason TEXT` (settles first, then moves both columns),
  `agent-hub billing show [--org ID]`.
- **Direct path in the database** (the owner's wish): one statement
  `INSERT INTO hub.credit_account (org_id, balance_micro_usd) VALUES ('<org>', <micro-USD>) ON CONFLICT (org_id) DO
  UPDATE SET balance_micro_usd = EXCLUDED.balance_micro_usd;` sets the balance.
  Because only `balance_micro_usd`
  changes, the hub's job `billing.settle` (every 5 s and at start) locks the row, sees `balance ≠ booked`, writes a
  `manual` history entry with the difference, the audit row `credit.changed` (actor `database`) and sets `booked =
  balance`, all in one transaction.
  Concurrent bookings keep working (the settle moves both columns together), so a
  hand-set value is never lost and never corrupts the books.
  Adding instead of setting is `UPDATE hub.credit_account
  SET balance_micro_usd = balance_micro_usd + <micro-USD> WHERE org_id = '<org>';` (reading and then writing a value
  would lose the bookings in between).
- **Start credit**: setting `AGENT_HUB_BILLING_START_CREDIT_USD` (default 0).
  Accounts exist only while billing is
  active: every organization without one – existing ones at the first settle after the first price list came into
  force, new ones at their first booking or settle – gets an account with the start credit **as set at that moment**
  (history `start`); until then an organization counts with the configured start credit.
  `price-list add` names the
  organizations that would be exhausted when the list comes into force and refuses without `--confirm`, so a release
  with start credit 0 cannot stop everyone by accident.
  *Since 2026-11-25 the setting stays 0:* there is no
  automatic start credit ([E-14](../KONZEPT.md#e-14)); the operator distributes credit by hand, also before the first
  price list (a credit creates the account at once).
- **Exhausted** means a price list is in force and the balance is ≤ 0.
  A booking may take the balance below 0 (a
  request in flight is booked in full); the overdraft is bounded by the stop rules below.

### 6. Enforcement
- **No new paid start**: the scheduler drops platform devices from the candidates of an exhausted organization; with
  an org device left the session runs there (own hardware stays usable), otherwise the task waits `scheduling` with
  the reason `credit_exhausted` (text in the web) and is placed automatically when credit arrives (signal
  `credit.changed` → re-scheduling of the org, like `log.appended`).
  The budget hook H4 (`subagent.request`) answers
  `credit_exhausted` for a session on a platform device (DFX access exists only there).
- **Controlled stop**: `GET /v1/device/state` gains `billing: {orgs: {<org>: {exhausted}}}` for the assigned
  organizations, plus `api: 1` and `active` (always present on a hub of this release: the runner sends `runtime` items
  and the new `usage` fields only to such a hub).
  When an org becomes exhausted or not exhausted (settle, operator,
  a price list coming into force) the hub sends the content-free hint `reconcile {}` to the org's devices, so runners
  react within seconds, not at the next 30 s fetch.
  The runner stops every chargeable session of an exhausted
  organization (all sessions of a platform device): a working main session is interrupted, then suspended; the
  transition `suspended` carries `credit_exhausted`; a subagent session is stopped (`stopping`/`stopped` with
  `credit_exhausted`; its operation fails and the parent learns it as for any ended subagent).
  No prompt is handed to a
  session of an exhausted org on a platform device and no suspended one is resumed (a follow-up prompt stays pending,
  never refused); a session the hub placed in a race is paused right after its start by the same rule.
  The pause is
  taken under the delivery lock of the session; a `suspend` the guest refuses while the interrupted turn ends is asked
  again.
  The session keeps its transcript and is resumable as after
  an idle suspension.
  (Amended 2027-01-02 by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md), rule [E-109](../KONZEPT.md#e-109):) the sentence "a working main session is interrupted, then suspended" is replaced for the target design: the session is interrupted and ended with its final archive and the reason `credit_exhausted`.
  When the organization is no longer exhausted, the hub orders the continuation, which starts a successor from the archive; nothing stays suspended on the device.
- **Continue after a credit**: when the organization is no longer exhausted the runner resumes the sessions it
  suspended for credit that were interrupted in a turn and delivers the fixed platform prompt "Credit is available
  again.
  Continue the interrupted work." (no user text; recorded in the runner table `runner.credit_pause`, delivered
  once with a stable prompt ID; the chat shows the session's `resuming` transition and the answer).
  Sessions that were idle stay suspended until the next prompt, as after an idle suspension.
- **Overdraft**: between the crossing of 0 and the stop lie one settle (≤ 5 s), the hint and the interrupt, and the runtime the runner has measured and not sent yet (up to about two minutes since 2026-12-31, section 3); the
  overdraft is bounded by that time.
  A runner of an older release does not stop sessions: runners are updated before
  the first price list is added (runbook).
- **Own resources**: a session on an org device with own access is never stopped, refused or charged.

### 7. Visibility
- `GET /v1/orgs/{org_id}/billing` (org members, read log): balance, exhausted, currency, price version in force with
  its prices, credit history, consumption and quantities per day (30 days) and per workgroup; `GET
  /v1/workgroups/{wg_id}/charges` (workgroup readers): sums and quantities per task (30 days); `GET
  /v1/tasks/{task_id}/charges` (workgroup readers): sums and quantities per session and kind.
  The web shows the balance in the header (warning when exhausted), the section "Credit and usage"
  in the organization settings (since [ADR-642](642-every-view-in-one-place.md), 2026-12-04, the page "Credit and
  usage" of the category "Organization", `/o/:org/billing`) and the charges in the task view.
  Nothing in the interface
  tops up credit.

### 8. The former "budget"
`PLATFORM_BUDGET_USD_PER_ORG_DAY` stays as an optional **daily safety cap of the operator** on the OpenRouter spend
(purchase cost, `usage_daily`), independent of credit; it is not a price and not the customer's balance.
`usage_counter`
keeps the cost information of every session (provider cost, list price equivalents) for the usage bar; the customer's
charges are `hub.charge`.

### 9. CHF equivalent of every booking for the books (owner's decision 19)
- The owner's accounting must keep a CHF equivalent of every booking; one central USD/CHF rate per day suffices.
  USD stays the leading currency (section 2); CHF exists only in the hub's books and the operator's export.
- `hub.fx_rate` [AO]: rate per calendar day (CHF per 1 USD, exact decimal with at most 8 places, stored × 10^8),
  source, set time, actor `operator`, reason.
  Set only by the operator command `agent-hub billing fx set` (audited
  `billing.fx_set`); the hub asks no outside service.
  A further rate of a day that has one is a **correction**: it
  needs a reason and applies to bookings made after it; bookings already made are never recomputed (they keep the
  rate they were booked with - the books must not change after the fact; a correction of the past is a new
  accounting entry outside the platform, if the accountant wants one).
- Every charge and every credit history entry (start, grant, set, manual) stores, once and immutably: the amount in
  micro-USD, `fx_n` (the rate row used), `fx_day`, `chf_per_usd_e8` and `amount_micro_chf` = round_half_even(USD ×
  rate) in micro-CHF.
  The day of a booking is its calendar day in **Europe/Zurich** (computed by PostgreSQL); the
  rate is the newest row of the latest day at or before it, so a weekend, a holiday or a failed job takes the day
  before and the booking shows which day it used.
  Billing never stops for a missing rate; the settle job logs a
  warning once an hour when the newest rate is older than 4 days, and `agent-hub billing fx show` exits 1 then (for a
  monitoring job).
  Without any rate `price-list add` and `billing credit` refuse (billing cannot be switched on).
- CHF sums are the sums of the stored equivalents (each booking rounded once).
  The export `agent-hub billing export
  --from D --to D [--org ID] [--format json|csv]` lists every booking of the period (Europe/Zurich days) with time,
  organization, kind, USD, rate, rate day, CHF and reference (charge with workgroup, task, session or credit entry);
  no content of tasks; audited `billing.export`.
- Source of the rate: the daily rates of the Federal Office for Customs and Border Security (BAZG), the rates the
  Federal Tax Administration names for VAT; the operator's daily job sets the rate valid on each day (runbook).

## Change (2026-12-04): the hub computes the customer prices and the totals

Owner's decision of 2026-12-04: a business figure is computed once, by the hub.
The web and the agent tool used to
derive the customer prices from the raw document of the price list in force (model price × factor `platform`, the
hourly prices without `default`) and to add the token and runtime charges of each consumption row.
The hub now serves
both: `price_list.customer` of `GET /v1/orgs/{org}/billing` (`agent_hub.billing.prices.customer_prices`, in the order
of the list's document) and `total_micro_usd` on every consumption row (day, workgroup, task, session, person).
The
clients show them and compute neither (12-billing.md sections 6 and 9).
Neither figure is stored, so no stored value
keeps an older formula.

## Consequences
- Billing is metadata at the hub (amounts, token counts, seconds); no content, so zero knowledge is unchanged.
- Release order: hub first (accepts the old items, publishes `billing`), then runners, then the credit the operator
  distributes and the first price list.
  The migration only adds tables; an older runner keeps working (tokens billed
  by the fallback, runtime not measured, sessions not stopped).
  Rolling the hub back below this release is not
  supported once runners of this release pushed `runtime` items (an older hub refuses the kind); `agent-hub migrate`
  already refuses to run an older hub on a newer schema.
- `hub.charge` keeps one row per model request and per runtime interval for the books; it has no retention (sums for
  the dashboard come from `charge_daily`).
- Token counts are measured by the guest gateway inside the VM; their trust rests on the guest isolation (ADR-008).
  A later step can reconcile them against the provider's own usage figures.
- A platform device is trusted for its measurements (it is DFX hardware); an org device cannot cause a runtime charge.

## Alternatives considered
Pricing at the runner (prices would need a runner release and the hub could not version them), OpenRouter's reported
cost × factor (not versionable, unknown for subscriptions), one ledger row per booking with a running balance (hot row
per org), a balance column the operator edits without a booked column (a hand edit would be invisible in the history),
charging a shared session VM in full to every session (charges the VM several times), stopping sessions in the hub
(only the runner can interrupt and suspend), a payment method (excluded by the owner).

## Deviation from DESIGN.md
None beyond ADR-002.
