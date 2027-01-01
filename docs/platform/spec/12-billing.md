# 11 Billing: usage charges and prepaid credit

Status: binding (KOR-31, ADR-062; case 3 and the provider-key booking: KOR-50,
[ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §7).
Concept: ideas 45–47 and section 16.
Amounts are integers in micro-USD unless a
field says USD.

## 1. Terms
- **DFX model access**: tokens through the platform's OpenRouter key (`model_access = platform`) or an operator
  subscription (ADR-052).
  **Own access**: the user's own `claude_subscription` or `anthropic_api_key`.
- **DFX hardware**: a device with `kind = platform`.
  **Own hardware**: `kind = org`.
- **Cases of idea 46**: (1) DFX hardware + DFX model access: tokens and runtime; (2) DFX hardware + own access:
  runtime; (3) own hardware + DFX model access: tokens, through a limited OpenRouter key per org device (the
  **provider key**, ADR-081 §7), booked from the provider's own figures (§4a); (4) own hardware + own access: free.
- **Cost class** (ADR-081 §1): `own` (own subscription or API key) and `dfx` (operator subscription, platform access
  or a provider key).
  Inside a class the hub moves a session by itself (ADR-818: the hub decides the model access,
  the runner carries its order out); from `own` to `dfx` only with the owner's
  setting `fallback.own_to_dfx` or the task's consent, so no charge arises without consent.
- **Charge**: one booking of tokens or runtime, priced by one price list version.
- **Cost bearer**: the organization of the session.
- **Exhausted**: a price list is in force and the organization's balance is ≤ 0.

## 2. Price list
```json
{
  "currency": "USD",
  "valid_from": "2026-11-24T00:00:00Z",
  "tokens": {
    "factors": {"platform": 1.25, "operator": 0.5},
    "models": {"deepseek/deepseek-v4.1-flash-1017": {"input": 0.15, "output": 0.6, "cache_read": 0.003, "cache_write": 0.15}},
    "default": {"input": 4.0, "output": 20.0, "cache_read": 0.2, "cache_write": 5.0}
  },
  "runtime": {"per_package_hour": 0.072, "mac_packages": 12, "mac_minimum_hours": 24},
  "note": "free text"
}
```
- `currency` must be `USD`.
  Token prices are **purchase prices in USD per million tokens** (≥ 0, at most 1000);
  `factors` (0 ≤ f ≤ 100) turn them into the customer price per DFX access kind.
  Thinking tokens are part of
  `output_tokens` and have no own price.
  A model without entry uses `default`.
- Runtime prices are USD per hour (≥ 0, at most 1000), in exactly one of two forms.
- The package form (rule E-84, [ADR-1085](../adr/1085-vm-sizes-are-cpu-packages.md) D11): a Lima VM of class M6 is 1, 2, 4, 8 or 12 packages of 1 CPU core, 2 GiB RAM and 15 GiB disk (the size table of M6 in `contracts/vm/packages.json`, owner decision of 2026-12-14).
  It costs 0.072 USD per core and hour, every kind alike (session, work, test, browser, subagent and CI VMs); the disk has no price of its own.
  On class M6 a VM of 12 cores is to get all the memory its device makes available to VMs (`device_budget` in the table; the runner gives it 24 GiB until that is built, ADR-1085 "What stays open") and is billed as 12 packages.
  `per_package_hour` is keyed by device class (`{"M6": 0.072}`; a bare number is the price of M6, as written before the classes) and names only a class sold.
  A Lima VM of a platform device is charged unless the device's stored class is not sold: one of class M5 (the operator's own workspace devices) is never charged, while its reserved capacity is still recorded for the USD equivalent; one of a device without a class is charged as before the classes.
  `mac_packages` the package hours one hour of a dedicated Mac (ADR-325, a whole Mac mini) costs, so its price is derived and never a second number (12 packages: what a VM of 12 packages costs).
  `mac_minimum_hours` (optional, 0 to 744, 0 when absent) the hours a dedicated Mac costs at least; the minimum charge is derived as well (24 h × 0.864 = 20.736 USD) and shown by the public offers (`03-api.md` §4.1).
  The first Mac tick of an assignment (the task's latest succeeded `mac.request` up to the tick's end; an item without `ticks` is one tick, section 4) books the minimum once (a `runtime` charge with `mac_request` and `mac_minimum_hours`), and the share of every Mac tick inside those hours after the assignment is covered by it; only Mac time beyond them is charged (`agent_hub.billing.outbox.mac_minimum`).
  The hours covered are those the booked minimum paid: a later price list without a minimum or with another one changes nothing for an assignment whose minimum is booked, and the list in force names the hours only when a minimum is booked.
  A Mac of a workgroup's booking (ADR-1106) is charged by its booking only: the runtime handler hands its items to `agent_hub.billing.mac.charged_as_booking` before this minimum is asked, so a booked Mac never pays two minimums (test `test_a_booked_mac_is_never_charged_a_second_minimum_by_the_package_list`).
  `per_hour` (also `per_hour.mac`) belongs to the size form only, so a list of the package form that names it is refused.
  The packages of a VM are its cores; a VM of an older size with more RAM than twice its cores counts max(cores, ⌈memory_mib / 2048⌉), and an item of an older runner that names only its size counts the capacity that size had (`standard` 4, `large` 8, `xlarge` 16, a session VM 4).
- The size form of the lists stored before (`per_hour` per size: `session` the workgroup VM, `standard`, `large`, `xlarge` the work VM sizes, `mac`, and `default` for an unknown size) stays valid and is charged as before.
  An item of a runner of the packages names no size; under the size form it takes the smallest old size with at least its cores (`standard` up to 4, `large` up to 8, `xlarge` up to 12).
- A list with both forms (a key of the package form next to `per_hour`), with only one of the two keys of the package form, or with neither form is refused (`price_list_invalid`).
- Unknown keys are refused (`price_list_invalid`), so a typo never silently prices 0.
- Token charge = round_half_even(Σ count_k × price_k × factor) micro-USD (USD per Mtok = micro-USD per token).
  Runtime charge = round_half_even(runtime_ms × hourly price / 3.6) micro-USD; under the package form the hourly price of a Lima VM is packages × `per_package_hour`, that of a dedicated Mac `mac_packages` × `per_package_hour`.
  An item with `ticks` (section 4) is charged the sum of this per tick, each rounded.
- The list of the packages is `docs/platform/billing/price-list-2026-12-14.json`: 0.072 USD per package hour, a dedicated Mac at 12 packages (0.864 USD per hour) and at least 24 hours (20.736 USD), tokens and factors unchanged.
  The price (ADR-1085 D11): a Mac mini M6 (CHF 1299 = USD 1511.78 at 1.1638) and a year of electricity (613.2 kWh at CHF 0.265 = CHF 162.50 = USD 189.12) cost USD 1700.89; over the 26280 package-hours of a year at 25 % utilisation that is 0.0647, divided by 0.9 for the 10 % referral 0.0719, rounded up to 0.072 (check: 26280 × 0.072 × 0.9 = 1702.94).
  It names no `valid_from`: no hub puts it in force, which stays a separate order.
- `docs/platform/billing/price-list-2026-12-22.json` is that list with every model the example catalog
  (`contracts/model-catalog.example.json`, the hub's catalog of a release) offers through DFX access and that list
  lacked, each at the catalog's price: the two models of 2026-12-22, `claude-opus-5-6` and `claude-sonnet-5-6` (the
  provider's list prices, the same as their 5.5 models), and ten older models of `access.subscription.allowed`
  (`claude-fable-5-1`, `claude-fable-5`, `claude-opus-5`, `claude-opus-4-8`, `claude-opus-4-7`, `claude-opus-4-6`,
  `claude-opus-4-5`, `claude-sonnet-5`, `claude-sonnet-4-6`, `claude-haiku-4-5`), so `price-list add` took it at the
  catalog of that day (the list of 2026-12-14 lacks twelve).
  Everything else is as 2026-12-14, also the prices of the models it kept, where they differ from the catalog, and it
  names no `valid_from` either (test
  `test_the_list_of_2026_12_22_lacks_no_dfx_model_of_its_day_and_prices_the_added_ones_as_the_catalog`).
- `docs/platform/billing/price-list-2026-12-31.json` is the list of 2026-12-22 with the one model the example catalog
  gained through DFX access on 2026-12-31, `deepseek/deepseek-v4.1-flash-1214`, at the catalog's price: the provider's
  list price read on 2026-12-31 (input 0.15, output 0.60, cache read 0.003 USD per million tokens; no cache write
  price is listed, so it stands at the input price, as for the 1017 model).
  The provider's own endpoint doubles these prices on weekdays from 01:00 to 04:00 and from 06:00 to 10:00 UTC; a
  list has one price per model and names the ordinary one, and the cost a session records is the one the provider
  reports per request wherever it reports one.
  `missing_models` finds none for it, the list of 2026-12-22 lacks exactly that model, everything else is unchanged,
  and it names no `valid_from` (test
  `test_the_list_of_2026_12_31_lacks_no_dfx_model_and_prices_the_added_one_as_the_catalog`).
  Billing is off and no list is in force: the newest list is added only with the owner's order to switch billing on,
  or where a list is already in force; a release of the catalog adds no list.
- Real cost and computed cost stay apart (owner decision of 2026-12-14): not charged never means not computed.
  The real cost is the charge against the credit above (an M6 Lima VM: packages × `per_package_hour`; a dedicated Mac: `mac_packages` × `per_package_hour`; an M5 Lima VM and every org device: 0).
  The computed cost is the USD equivalent at the market prices (`hub.market_price`, ADR-477 section 7) that `agent_hub.consumption.outbox` records for every valid `runtime` item of every device, class and VM kind, charged or not.
  A VM no session held consumes all the same: its `runtime` item names its bearer (`bearer_kind`, `contracts/outbox/objects.json` `body_runtime`), and the hub records it by that bearer in `hub.unheld_cost_hour` with its USD equivalent and charges nothing.
  The bearers are `workgroup` with `wg_id` (its VM idle before its stop), `device` with `device_id` (the pushing device: the warm pool) and `mac` with `mac_id` (a dedicated Mac between tasks); `session` with `session_id` is the default of an older runner.
  An item that names no capacity still records one: the capacity of its former size, the largest for an unknown size, and for a workgroup VM 4 cores, 8 GiB and 20 GiB; a part it leaves out follows from its cores and the class of the device.
  At the market prices of 2026-12-02 one M6 package hour computes to about 0.0311 USD (vCPU 0.0229 + 2 GiB RAM 0.0061 + 15 GiB disk 0.0021) against its price 0.072; an M5 VM computes by the RAM and disk of its row of the M5 table (16 cores and 48 GiB about 0.514 USD per hour before disk), never charged; a Mac hour to 0.65 USD against 0.864.
- Version in force at time t: the row of `hub.price_list` with the greatest `valid_from` ≤ t (ties: highest version).
  A tick of a `runtime` item (section 4) that spans a `valid_from` is split there in proportion to time, and each part of the item is charged by the version in force while it ran; a part before the first version is free (`agent_hub.billing.prices.priced`).
- `price-list add` refuses a list without an entry for a model the hub's model catalog offers through DFX access
  (`access.platform.allowed`, `access.subscription.allowed`), so a DFX model is never priced by `default` by accident.

## 3. Data (hub, migration 0014)
- Table: `hub.price_list` [AO]
  - Columns: `version` int PK ≥ 1, `valid_from` timestamptz, `document` jsonb, `created_at`
  - Notes: append-only
- Table: `hub.credit_account`
  - Columns: `org_id` uuid PK, `balance_micro_usd` bigint, `booked_micro_usd` bigint default 0, `updated_at` timestamptz default now(), `refilled_at` timestamptz NULL, `opened_at` timestamptz NULL
  - Notes: balance may be negative
  - `refilled_at` (migration `20261227164500_credit_account_refilled`): when the balance, less the pending charges, last rose from zero or less to more while a price list was in force (`03-api.md` §4.6.2 point 9).
    The hub writes it with its bookings, a trigger at the change of a balance by hand (migration `20261227193500_credit_account_refilled_at`: the time of the change itself, also of one back to the booked balance).
  - `opened_at` (migration `20261227215838_credit_account_opened_at`): when the account was opened by hand with more on it than the pending charges while a price list was in force; NULL for every other account.
    A trigger writes it when a row is inserted without it, and never replaces a time that is there.
    One exception: a restore inserts the accounts of a backup before their pending charges.
    So an account without this time whose balance by hand was not settled yet gets the time of the restore when that balance is above zero and a price list is in force, whatever its pending charges are.
    It counts like `refilled_at` only without a start credit, since an organization without an account counts with that.
- Table: `hub.credit_entry` [AO]
  - Columns: PK (`org_id` uuid, `n` integer ≥ 1, numbered per org), `at`, `kind` (`start`,`grant`,`set`,`manual`,`purchase`,`referral`), `amount_micro_usd` (signed), `balance_micro_usd` (after), `reason` text NULL (≤ 500), `actor` text (`operator`,`database`,`hub`)
  - Notes: history of credits
  - Kinds `purchase` and `referral`: section 11
- Table: `hub.charge` [AO]
  - Columns: `id` uuid PK, `org_id`, `wg_id`, `task_id`, `session_id`, `device_id`, `origin_seq`, `kind` (`tokens`,`runtime`), `at`, `amount_micro_usd` ≥ 0, `price_version`, `quantity` jsonb (token counts + model + access, or runtime_ms + vm_kind + vm_id with size under a list of the size form, packages under one of the package form)
  - Notes: UNIQUE (`device_id`, `origin_seq`); indexes (`org_id`,`at`), (`task_id`), (`session_id`)
- Table: `hub.charge_pending`
  - Columns: `charge_id` uuid PK, `org_id`, `amount_micro_usd`
  - Notes: charges not yet settled into the balance
- Table: `hub.charge_daily`
  - Columns: PK (`org_id`,`day`,`wg_id`,`device_id`,`kind`), `amount_micro_usd`, `quantity` bigint (tokens or runtime ms)
  - Notes: one row per device (ADR-037)
- Table: `hub.dfx_key` (migration 0025)
  - Columns: `request_id` PK, `org_id`, `device_id`, `key_ref`, `envelope` (ciphertext), `booked_micro_usd` (highest cumulative provider spend booked), `revoked_at`, `closed_at`, … (`02-data-model.md` §2.8)
  - Notes: one live key per org device and organization
- Table: `hub.dfx_key_cost` (migration 0025)
  - Columns: (`device_id`,`session_id`) PK, `org_id`, `cost_micro_usd`
  - Notes: provider cost reported by the sessions since the last booking

Migration 0025 also adds `hub.charge.part` (unique with `device_id`, `origin_seq`): one `dfx_key_usage` item books one
row per session share; the share no session reported has no workgroup, task or session (kind `tokens` only) and is
kept in `charge_daily` under the nil workgroup ID.

Balance of an org = `credit_account.balance_micro_usd − Σ charge_pending.amount_micro_usd` (the start credit while it
has no account).

## 4. Outbox items (runner → hub, `03-api.md` §6.1)
- `usage` (existing) gains optional `model` (model ID), `access_origin` (`own`, `operator`, `platform`; AUD-04 W10) and `at` (time of the request).
  Without
  them the hub uses the session's `model_id`, DFX access = `model_access = platform` or (`model_access` unknown and
  `cost_basis = provider`), and its receive time.
- Work and test VMs (KOR-43, ADR-080 §4): `workvm/billing_vms.py:VMS` gives every `running` work VM and run VM to the
  meter as `vm_kind` `work` with its cores, RAM and disk (an older runner: its size name); a task VM is split evenly
  between the task's sessions in a holding state on the device (its requester when none holds it), a session VM and
  a run VM go to their session.
  A stopped VM (paused session) costs nothing.
  Without credit no new work or run VM
  starts, running runs end `cancelled` and running work VMs are stopped (13-work-vm.md §7).
  Granularity of the meter
  as for session VMs: a VM is counted from the first tick that sees it until the last (at most 5 s at each end).
- Items: the meter measures every 5 s and sends one `runtime` item per bearer and VM for about 120 s (`ITEM_S`), earlier when the person, capacity, booking, holder or number of holders changes or the VM stops (ADR-062 §3).
  No combined item spans a full UTC hour, the first interval of a dedicated Mac is always sent at once, and one tick sends at most 10 other items.
  Until it is sent, the runtime is kept in `runner.billing_item`.
  Towards a hub before `billing.api` 5 the runner sends one item per measurement instead, also what it had combined before the hub went back to that version (`05-runner.md` §2.3).
- Dedicated Macs (ADR-325, 17-dedicated-mac.md §9): `mac/billing_vms.py:VMS` gives every assigned Mac to the meter as
  `vm_kind` `mac`, size `mac`, from its assignment to its release; a task Mac is split like a task VM, a session Mac
  goes to its session.
  The erase of a box afterwards is device overhead and not billed.
- Browser VMs (KOR-44, ADR-085 §2): a browser VM (scope `browser`) is billed like a run VM – `vm_kind` `work`, 4
  packages, to its session – through the same extension point; without credit no browser opens and an open one is
  closed (`credit_exhausted`).
- `runtime` (new): `{session_id, vm_id, vm_kind: "session"|"work", size?, from, to, runtime_ms}` with `0 < runtime_ms ≤
  to − from` (ms), `runtime_ms ≤ 3 600 000` and `to − from ≤` one hour (ADR-1010 §4), `to` at most 300 s after the
  receive time.
  Scope: a session of an
  org the device serves (`403 forbidden` otherwise, `404 not_found` for an unknown session).
  Charged only when the
  pushing device is a platform device.
  The runner sends it only to a hub whose device state has `billing.api`.
  From `billing.api` 2 (ADR-477 §7) the item carries the VM's `cpus`, `memory_mib` and `disk_gib` (none for a Mac),
  the meter runs on every device kind also while no price list is in force, and the hub records every item's reserved
  capacity in `reservation_counter` for the USD equivalent at market prices; the charge stays as above.
  From `billing.api` 3 (the VM packages) the hub takes an item without `size`: a runner of the packages names the capacity only, and an item with neither `size` nor `cpus` is refused (`request_invalid`).
  From `billing.api` 4 (ADR-1106, contracts/changes/MAC-BOOKING-RUNTIME.md) the hub takes `names_booking` and `booking_id` on an item of a dedicated Mac.
  The runner marks every Mac item it meters under `billing.api` 4 (`names_booking`) and names the booking of a Mac it holds for a workgroup; the hub covers a marked item by a booking's minimum period only for the booking it names, and an unmarked item by workgroup and device as before (`agent_hub.billing.mac.booking_of`).
  An item of another kind with either field, and a `booking_id` without `names_booking`, is refused (`request_invalid`).
  From `billing.api` 5 (ADR-062 §3, contracts/changes/ADR-062-ticks-of-a-runtime-item.md) the hub takes `ticks`: the 2 to 1000 measurements a combined item holds, `[length, share]` each in milliseconds, one after the other from `from` to `to`.
  The lengths must add up to `to − from` and the shares to `runtime_ms`, and no share may be longer than its length; else the item is refused (`request_invalid`).
  The hub charges and records each measurement as an item of its own (`agent_hub.billing.ticks`); an item without `ticks` is one measurement.
  A booking a member cancelled while it waited for its box (`void` with `ended_by`) is charged nothing as long as the device assigned no box to the booking.
  A box the device had already assigned to the holder before the cancel reached it is an actual allocation, metered from its assignment and kept for its minimum period (E-86), also before its account is prepared; its items, which name the `void` booking, match no booking and are charged at the Mac hour like every Mac of no booking (`agent_hub.billing.mac`).
- The runner sends the new `usage` fields only to a hub whose device state has `billing.api` (older hubs refuse
  unknown fields).
  The hub reads `access_origin` only from platform devices; `operator` and `platform` are charged with the factor of
  that name, `own` is free.
  An item is free as well, whatever origin it reports, when its `subscription_id` names a subscription of the session's owner that served that person's own sessions at the request time (`agent_hub.subscriptions.shared.own_times`).
  A use that was changed, or a subscription that was removed or moved, before the item arrives changes nothing of that: the hub reads the replaced use in `row_history`.
  The runner adds up the requests of ten seconds in one item (`agent_runner.model.merge`), and names each of them with its time and counts in `parts` where the hub judges by the subscription.
  The hub judges each part on its own and charges the ones that were not free, at the time of the last of them.
  The hub refuses an item whose parts do not add up to its counts or whose last part has another time than the item, so nothing is charged that is not counted.
  An item of an older runner has no `parts` and is judged as a whole by the time of its last request.

## 4a. Case 3: the provider key of an org device (ADR-081 §7)
> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §2 (rule [E-62](../KONZEPT.md#e-62), step P3): the
> issuer and the provider's management key belong to the central executor of the platform, never to a runner device;
> "the elected issuer (a platform device …)" below describes the state built today.

- The elected issuer (a platform device with the provider's management key) creates one key per active org device of
  an organization that is not exhausted, while billing is active; the org device holds it sealed and uses it as
  `platform` access.
  The usage items of such sessions carry the origin `platform`; the hub does **not** charge them
  (an org device can neither cause nor avoid a charge).
  They only record the session's provider cost in
  `hub.dfx_key_cost` (the weights of the split).
- `dfx_key_usage {key_ref, org_id, device_id, spent_micro_usd, at}` (from the issuer only, every 60 s): the provider's
  **cumulative** spend of the key.
  The hub books `spent − booked_micro_usd` when it is positive and raises
  `booked_micro_usd` to `spent` in the same transaction; an equal or lower figure books nothing.
  A repeated report, a
  new issuer after a failover or a crash therefore never books twice or loses anything.
- Booking: kind `tokens`, amount = round_half_even(difference × factor `platform`) (the provider cost is the purchase
  price), split over the sessions of that device and organization by the provider cost they reported since the last
  booking (largest remainder); the share without any reported session cost stays with the organization and the
  device (no workgroup, task or session).
  Quantity `{source: "provider_key", key_ref, cost_micro_usd}`.
  A revoked key
  stays listed until its final spend is reported and booked.
- Bounding: the hub divides the organization's balance (÷ the `platform` factor) evenly over its keys, at most
  `AGENT_HUB_DFX_KEY_HEADROOM_USD` (default 5) each, as `headroom_usd`; the issuer sets the key's provider limit to
  `spent + min(headroom_usd, AGENT_RUNNER_DFX_KEY_MAX_HEADROOM_USD (default 5))` on every poll, within its own room of
  `AGENT_RUNNER_DFX_KEY_MAX_USD_PER_DAY` (default 500) per UTC day for all keys of that issuer together.
  An exhausted
  organization gets `disabled: true`; a device that leaves the organization or is removed gets `revoke: true`.

## 5. Device state (`GET /v1/device/state`)
`billing`: `{"api": 5, "active": bool, "orgs": {"<org_id>": {"exhausted": bool}}}`, always present on a hub of this
release; `active` = a price list is in force; `orgs` lists every organization with a workgroup assigned to the device.
When an org's `exhausted` changes the hub sends `reconcile {}` to the devices assigned to it.

## 6. Hub API
- `GET /v1/orgs/{org}/billing` (browser, `org:member`; read log `read.org.billing`):
  `{currency, balance_micro_usd, exhausted, billing_active, price_list: {version, valid_from, body, customer} | null,
  credits: [{at, kind, amount_micro_usd, balance_micro_usd, reason, actor, referral?: {invite_ids}}] (newest 100), days: [{day,
  tokens_micro_usd, runtime_micro_usd, total_micro_usd, tokens, runtime_ms}] (last 30 UTC days), workgroups: [{wg_id,
  tokens_micro_usd, runtime_micro_usd, total_micro_usd, tokens, runtime_ms}] (last 30 days), credits_truncated?:
  true}` (`credits_truncated` when older credit entries exist, ADR-086 section 2).
  `referral` is present only on a credit entry of kind `referral` (section 11).
  `customer` is computed by the hub
  from the list in force: `{tokens: [{model, input_usd_per_million, output_usd_per_million}], hourly: [{size,
  usd_per_hour}], per_package_hour?, mac_usd_per_hour?, mac_packages?}` - per model of the list, in the order of its document, the purchase price times the factor
  `platform`; per VM size the hourly price, without `default`.
  Under a list of the package form `hourly` is empty, `per_package_hour` is the price per package (1 core, 2 GiB RAM, 15 GiB disk) and hour, `mac_packages` the package hours one hour of a dedicated Mac costs and `mac_usd_per_hour` that hour's price, computed by the hub.
  The clients show it and compute no price themselves.
- `GET /v1/orgs/{org}/billing?limit=` (1-200): the same answer with at most `limit` rows of every list, for a page that shows a few of each (`contracts/changes/LISTS-BILLING.md`).
  The newest `credits`, the newest `days` (newest first), the `workgroups` and `people` with the largest amounts, and the first `price_list.customer.tokens`; `price_list` has no `body`.
  It adds `totals: {credits, days, workgroups, people, token_prices}`, the rows of each whole list (counted up to 10001: 10001 means more than 10000).
  It also adds `series: {days, tokens_micro_usd, runtime_micro_usd}`, the amounts of every day of the 30 with consumption, oldest first, for the chart of the days.
  The balance and every other figure stay those of the organization.
- `GET /v1/orgs/{org}/billing?part=&before=&limit=`: one page of one list, `part` being `credits`, `days`, `workgroups`, `people` or `token_prices` -> `{currency, part, <part>: [...], next_before, total}` (`limit` 1-200, default 50; `before` the `next_before` of the previous page, null at the end).
  The order is that of the answer with `limit`; `token_prices` holds the rows of `price_list.customer.tokens`, and its pages stay in the price list of the first page.
  `credits` and `days` take `sort`, `newest` (the order without it) or `oldest`; `before` then belongs to that order and that list, and `sort` with another `part` or without one is `400 request_invalid` at `/sort` (`contracts/changes/LISTS-VIEWS-TIMES.md`).
  A `before` that names a price list that was never in force is refused like one of an unknown price list: one whose `valid_from` is still to come, and one that a higher version with the same `valid_from` replaced (section 2).
  A workgroup or person whose amount changes between two pages may move: above the cursor it is missing until the list is read again, below the cursor it comes a second time.
  Another `part`, a `before` without `part` and a malformed value answer `400 request_invalid`.
- Every consumption row of these answers (a day, a workgroup, a task, a session, a person) names `total_micro_usd`,
  its token plus its runtime charges, computed by the hub.
- `GET /v1/workgroups/{wg_id}/charges` (browser, `wg:read`; read log `read.workgroup.charges`): `{tasks: [{task_id,
  tokens_micro_usd, runtime_micro_usd, total_micro_usd, tokens, runtime_ms}] (last 30 days, by total descending, at
  most 200; `truncated: true` when cut), total_micro_usd}`.
- `GET /v1/tasks/{task_id}/charges` (browser, `wg:read` of the task's workgroup; read log `read.task.charges`):
  `{sessions: [{session_id, tokens_micro_usd, runtime_micro_usd, total_micro_usd, tokens, runtime_ms}] (by first
  charge, at most 10 000; `truncated: true` when cut), total_micro_usd}`.
- Both charge lists take `?before=&limit=` (optional, 03-api.md section 1 Pagination; ADR-086 section 2): one page
  (default 50, max 200) newest first by the UUIDv7 ID of the task or session (its creation order: a page stays stable
  while charges arrive) and `next_before` (the opaque cursor with the ID as key and time 0).
  `total_micro_usd` is
  always that of the whole workgroup (30 days) or task.
- Per person (KOR-46, ADR-083 §2): the org billing (last 30 days) and the task charges also carry `people:
  [{user_id, tokens_micro_usd, runtime_micro_usd, total_micro_usd, tokens, runtime_ms}]` (largest first; `user_id`
  null for unattributed consumption): every charge keeps the `triggered_by` of its `usage`/`runtime` item (the person
  whose instruction caused it); the booking to the organization does not change.
  The web shows the breakdown on the
  page "Credit and usage" of the organization and the task's Costs tab.
- Pages of a task's charges (LISTS-HUB-PARTS): every page of `GET /v1/tasks/{task_id}/charges` also carries `total`, the sessions with charges, and `people_total`, the rows of `people`, each counted up to 10001 (that many or more).
  With `?people=<n>` (1 to 200; the answer is then a page) `people` holds at most the first `n` rows of the next route; without it `people` stays whole.
- `GET /v1/tasks/{task_id}/charges/people` (browser, `wg:read` of the task's workgroup; read log `read.task.charges.people`): `{people, next_before, total}`, the rows of `people` page by page (`?before=&limit=`), largest `total_micro_usd` first, then by `user_id`, the row without a person last.
- Amounts in these answers are charges; `tokens` = input + output + cache read + cache write of charged requests.
- Errors: `credit_exhausted` (task/session reason, operation code).

## 7. Enforcement
- Where: Scheduler (`03-api.md` §4.6.2)
  - Rule: exhausted org: platform devices are not candidates; no candidate left → `scheduling`/`credit_exhausted`; `credit.changed` re-schedules the org
- Where: H4 (`subagent.request`)
  - Rule: exhausted org and requesting session on a platform device → `denied`/`credit_exhausted`
- Where: Runner (platform device)
  - Rule: exhausted org: main sessions interrupted (if working) and suspended with `credit_exhausted`, subagent sessions stopped with `credit_exhausted`; no prompt is delivered and no resume happens (a start placed in a race is paused right after it); not exhausted again: interrupted sessions resumed with the fixed continuation prompt

Chargeable session (runner view): every session of a platform device (runtime is charged), and on an org device every
session whose access is `platform` through the provider key (case 3, ADR-081 §7): the credit pause acts on those;
sessions on own access there are never touched.

## 8. Operator
- `agent-hub billing price-list add --file F [--valid-from ISO] [--confirm]` (valid_from ≥ now; default now; names
  the orgs that would be exhausted and refuses without `--confirm` while there are any) and `price-list show`.
- `agent-hub billing credit (--org ID | --all-orgs) (--add USD | --set USD | --purchase USD) --reason TEXT` (audit `credit.changed`).
  `--purchase` records credit one organization paid for (section 11).
- `agent-hub billing show [--org ID]` (balances, exhausted, price version).
- Setting `AGENT_HUB_BILLING_START_CREDIT_USD` (decimal ≥ 0, default 0): balance of a new account.
- Direct database path: see ADR-062 §5 and the runbook `docs/platform/runbooks/credit.md`.
- Requests (ADR-079 §4, E-05): when a task's attention record enters `credit_empty`, every user with the platform role
  `operator` gets one `operator.request` (`ref` = `credit_exhausted:<org>`) per organization and occasion (not again
  before a later `credit.changed` of the organization; not while an earlier one of the same reason is unread);
  `agent-hub platform waiting` lists the organizations waiting for credit.
  A start credit above 0 together with the
  switches of ADR-079 multiplies per new organization; the owner decided on 2026-11-25 that there is none
  ([E-14](../KONZEPT.md#e-14)): the setting stays 0.

## 9. Web
- Header item: balance (`$12.34`), red with "Credit used up" when exhausted; hidden when billing is inactive; a link to
  the page "Credit and usage".
- Page "Credit and usage" (`/o/:org/billing`, a page of the category "Organization", ADR-642; until then the settings
  section `/settings#billing`, which leads there) (USD only) (org): balance, exhausted notice ("Paid resources are paused until DFX
  adds credit.
  Own devices with own model access keep working."), the customer prices of the price list in force as
  the hub serves them (`price_list.customer`: per Mtok after factor, per VM hour), history of credits (newest first),
  consumption per day, per workgroup and per person with the hub's total of
  each row (the one place of the consumption per person; "Who used how much" links here, ADR-642).
  Each of these lists, the model prices and the market prices included, shows its first ten rows (`?limit=10`), and "Show all {n}" with the hub's total leads to its list page `/o/:org/billing/<credits|days|workgroups|people|prices|market-prices>`, which reads on while it is scrolled ([06-web.md section 12.3c](06-web.md#123c-calm-pages), C3).
  The chart of the days shows every day (`series`); a table's heads order its rows only while it shows the whole list.
  A list page keeps the hub's order and offers no other: an order made of the pages read so far would be computed while the page asks (KONZEPT E-101).
  No top-up control.
  For an admin also the market prices of the USD equivalent (ADR-477 §7, `GET /v1/orgs/{org}/market-prices`): every
  price with its source (provider, product, region, a link to the provider's price list), the day it was read, its
  valid-from, "(in force)" for the current one, and the resources without a price; nothing for anyone else.
  The
  prices are read again with every read of the balance - on "Reload" and while the section is open (owner rule
  2026-12-10: the balance changes with every booking) -; a failed read is an alert, never the list of an earlier read.
- Task view: the tab "Costs", the one place of the task's charges: per session (tokens, runtime, newest first) and total,
  per person; the tab "Details" shows the total as the link to it, the tab "Consumption" no charges (ADR-642); a
  provider-key share without a session is visible in the organization's consumption only.
  The tab shows the first ten rows of each list, and "Show all {n}" leads to the list page (06-web.md section 12.3c, C3).
  On the list page the sessions are the windowed list `task.charges` (ADR-086 section 1), read page by page while scrolling.
- Section "Model access" (user, on the page "Model access" of the category "AI subscriptions", ADR-642): "Use DFX access when my own subscription is used up" (default off) and
  "… when the organization's subscriptions are used up" (default on), ADR-081 §1; the card `quota_choice` asks per
  task.
- Reason text `credit_exhausted` for tasks waiting and sessions suspended; the person sees that credit has been
  requested from DFX (ADR-079).

## 10. Books: CHF equivalent (owner's decisions 18 and 19, ADR-062 §9)
- `hub.fx_rate` [AO]: `n` PK, `day`, `chf_per_usd_e8` (CHF per USD × 10^8, > 0), `source`, `set_at`, `actor`
  (`operator`), `reason` (required for a further rate of the same day).
- `hub.charge` and `hub.credit_entry` gain `fx_n`, `fx_day`, `chf_per_usd_e8`, `amount_micro_chf` (all set or all
  null; null only for a booking made before any rate existed).
- Rate of a booking: newest row of the latest day ≤ the booking's day in Europe/Zurich.
  CHF = round_half_even(micro-USD
  × chf_per_usd_e8 / 10^8) micro-CHF, once per booking.
- Operator: `agent-hub billing fx set --day D --rate R --source S [--reason TEXT]`, `fx show` (exit 1 when missing or
  older than 4 days), `fx list [--from D] [--to D]`, `export --from D --to D [--org ID] [--format json|csv]` (fields
  `at, org_id, kind, amount_micro_usd, chf_per_usd, fx_day, amount_micro_chf, reference`).
- Users see USD only: no CHF in the web, in the user APIs or in the device state.

## 11. Referral credit (rule E-85, ADR-1104)
Whoever brought a customer to the platform receives `RATE_PERCENT` (10) % of the part of every VM charge of that customer that purchased credit paid, as platform credit, without a time limit (`agent_hub.billing.referral`).
Behind the feature switch `referral` (`src/agent_hub/features.json`).

- **Relation:** the genesis of a private organization through a platform user invitation records `hub.referral` (`org_id` the new organization, `referrer_org_id` the private organization of the invitation's creator, `invite_id`, `since`); an invitation of the operator or of a user without a private organization records none.
  The migration takes the relations of existing organizations from their invitations with `since` = its own time.
- **Purchased and other credit:** `agent-hub billing credit --org ID --purchase USD --reason TEXT` records bought credit (kind `purchase`); every other kind is other credit.
  The settle of an organization first takes its new credit entries in their order into `hub.credit_origin`: a positive amount pays the deficit first, its earning runtime part first, then adds to purchased or other credit; a negative amount takes other, then purchased credit, the rest is deficit.
  Then it takes its settled charges, oldest first: purchased credit first, then other credit, the rest is deficit (for an earning charge also earning runtime deficit); each split is recorded once in `hub.charge_cover`, and only a stored split changes the credit.
  This runs whatever the switch.
- **Earning:** while the switch is on and billing is active, the settle of a referred organization records for its referrer the purchased part of each `runtime` charge at or after `since`, and the earning runtime deficit a purchase pays.
  Each source earns once: a charge when its `hub.charge_cover` row is stored, a purchase when its `hub.referral_paid` row is stored.
  The earnings are added into one row of `hub.referral_earning` per referrer, invitation and UTC day; a row booked meanwhile takes nothing more, the earning goes to the next day's row.
  It touches no other account.
  Token charges and token deficit, operator credit and referral credit earn nothing.
- **Booking:** at most once per UTC day: the referrer's first settle after 00:00 UTC (the job visits referrers with day rows not yet booked from before that day and no booking of that day) books all of them as one credit entry of kind `referral`.
  Its amount is `round_half_even((referral_earned_micro_usd + these) × RATE_PERCENT / 100) − referral_credited_micro_usd` (counters of the referrer's `hub.credit_origin`, `referral_day` the day of the last try); rows of the current day, and rows while that adds nothing, wait for the next day.
  The entry has actor `hub`, its CHF equivalent as section 10 and the audit row `credit.changed` with `sources`; each booked day row names it (`booked_entry_n`).
  Earnings already recorded are booked while billing is active, whatever the switch.
- **Bounded reads:** the settle job reads only rows not yet booked (partial index `referral_earning_due`), the booking one referrer's rows not yet booked (`referral_earning_unbooked`) and its counters in one row, the credit history the rows of one entry (`referral_earning_entry`); none reads the history.
- **Shown:** the credit history of `GET /v1/orgs/{org}/billing` names the invitations of a referral entry as `referral.invite_ids`; `agent-platform billing --org` shows them as `referral_invite_ids`.
  The web page "Credit and usage" shows only the kind ("Referral credit for customers you invited"), no invitation.
  Nothing of the referred organizations is shown.

- Table: `hub.referral` [AO]
  - Columns: `org_id` uuid PK, `referrer_org_id` uuid, `invite_id` text UNIQUE, `since` timestamptz, `created_at` timestamptz
  - Notes: CHECK `referrer_org_id <> org_id`; index (`referrer_org_id`)
- Table: `hub.credit_origin`
  - Columns: `org_id` uuid PK, `purchased_micro_usd` ≥ 0, `other_micro_usd` ≥ 0, `deficit_micro_usd` ≥ 0, `deficit_runtime_micro_usd` ≥ 0 (≤ deficit), `entry_n` ≥ 0, `referral_earned_micro_usd` ≥ 0, `referral_credited_micro_usd` ≥ 0, `referral_day` date NULL, `updated_at`
  - Notes: updated by the settle only; purchased + other − deficit = the settled balance
- Table: `hub.charge_cover` [AO]
  - Columns: `charge_id` uuid PK, `org_id`, `at`, `amount_micro_usd`, `purchased_micro_usd`, `other_micro_usd`, `uncovered_micro_usd` (each ≥ 0)
  - Notes: CHECK the three parts sum to the amount; index (`org_id`, `at`)
- Table: `hub.referral_paid` [AO]
  - Columns: PK (`org_id` the referred organization, `entry_n` its purchase entry), `earning_micro_usd` > 0, `at`
  - Notes: a purchase that paid earning runtime deficit earns once
- Table: `hub.referral_earning`
  - Columns: PK (`org_id` the referrer, `invite_id`, `day` date), `earning_micro_usd` > 0, `sources` ≥ 1, `booked_entry_n` NULL, `booked_at` NULL (both or neither), `updated_at`
  - Notes: an upsert only adds until the row is booked, then its booking is set once; partial indexes `referral_earning_unbooked` (`org_id`, `day`) and `referral_earning_due` (`day`, `org_id`) WHERE not booked, `referral_earning_entry` (`org_id`, `booked_entry_n`) WHERE booked
