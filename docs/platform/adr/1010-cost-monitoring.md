# ADR-1010: Cost monitoring - who causes which costs, and of what kind

Status: Accepted (2026-12-12, the owner's order of the same day)
Amended by [ADR-1085](1085-vm-sizes-are-cpu-packages.md) (2026-12-14, rule E-84): for a price list priced per package, the rate of a VM hour is the VM's cores × `per_package_hour` and that of a dedicated Mac hour `mac_packages` (12) × `per_package_hour`; the rates per size name stay for stored history.

- [KONZEPT](../KONZEPT.md): [E-58](../KONZEPT.md#e-58), [E-70](../KONZEPT.md#e-70), [E-66](../KONZEPT.md#e-66), [E-50](../KONZEPT.md#e-50), [E-75](../KONZEPT.md#e-75)
- Deviates from DESIGN.md: no
- Summary: An organization gets one cost monitoring, in the web client (`/o/:org/costs`) and in the agent tool (`costs overview`, `costs person`), for today, 7 days, 30 days or a chosen span:
  the real costs (the charges booked to the organization's credit) and the computed costs (the USD equivalent at market prices of ADR-477 §7) side by side and clearly apart, per responsible person (the assignee, else the person who opened the task; an agent resolved to its person), per cost type (tokens per model, vCPU, memory, disk, dedicated Mac, network egress;
  runtime and tokens for the charges), as a course per hour or day stacked by type, the top tasks, and the drill-down person -> tasks -> task consumption; the hub sums every figure in SQL from stored data and records the computed costs per hour from now on (`hub.cost_hour`), because the counters of ADR-477 carry no time; the function is behind the feature switch `cost_monitoring`.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's order (2026-12-12, verbatim):

> "Ich will eine komplette Übersicht über die generierten Kosten, inklusive der berechneten Kosten, die nicht wirklich
> angefallen sind, aber für Tasks berechnet werden.
> Heute sehe ich bei jedem Task, was er theoretisch gekostet hat, in
> CPU, RAM und so weiter.
> Für all das will ich eine saubere Übersicht, ein richtiges Monitoring: welche Mitarbeiter
> generieren wie viele Kosten, wie teilen sich die Kosten auf - ist es mehr CPU, mehr RAM und so weiter."

ADR-477 answers "what did this one task consume" (`GET /v1/tasks/{task}/consumption`, the tab "Consumption", `task
usage`).
Nothing answers it for an organization over a period, per person or per cost type.
Three facts of the stored
data decide the design:

1. The reservations (`reservation_counter`: vCPU, memory, disk, dedicated Mac) and the egress totals are **running
   totals per session without a time**: they say how much a session consumed, never when.
   A course per hour or day,
   and a period of "the last 7 days" of a long session, cannot be read from them.
   The token counters
   (`usage_counter`, `usage_model_counter`) are such totals too; a timed record of the tokens and their value exists
   only since `hub.token_usage` (hub migration `20261212095519_token_usage`, ADR-896 §8): per five-minute slot,
   session, person, access kind and model, at the request time (`at`, never after the receive time), complete from
   that migration on - its history before it holds only the requests a Claude subscription record served
   (`hub.subscription_usage`), with `cost_micro_usd` 0 (Alternatives considered).
2. The real charges (`hub.charge`) carry their time (`at`), organization, workgroup, task and session, and are indexed
   by `(org_id, at)`: they can be summed per period and bucket as they are.
3. The person a task belongs to is stored: `task.assignee_id`, the author of the task's first `task.meta` event
   (`hub.event`, the creator rule of ADR-715), `task.owner_id` (never null), and the person of an agent
   (`hub.agent.user_id`, `agent_hub.agents.store.acting_user`).

## Decision

### 1. Two kinds of cost, never added together

- Kind: **Real** (`real`)
  - What it is: Money booked to the organization's prepaid credit: the charges of DFX model access (tokens) and of VM runtime on platform devices (12-billing.md, ADR-062).
  - Where it is stored: `hub.charge` (one row per booking, `at`, `kind` `tokens` / `runtime`, `amount_micro_usd`)
- Kind: **Computed** (`computed`)
  - What it is: The USD equivalent of ADR-477 §7: what the consumption would cost at market prices - a comparison value, never money spent.
  - Where it is stored: `hub.cost_hour` (new, §4), priced with `hub.market_price`

The two overlap (a charged platform session also has an equivalent), so the hub never adds them into one figure.
The
page and the tool show them as two headline figures, each with its own split, and label them "Real costs (charged)" and
"Computed costs (equivalent at market prices)".

### 2. The cost sources and their formulas

- Type: `tokens` per model
  - Kind: computed
  - Formula and rate: the `cost_micro_usd` delta of each `usage` item: the provider's reported cost (`cost_basis` `provider`), else the model catalog's list price (`list_price`) or the subscription equivalent (`subscription_equivalent`) of the tokens (input, output, cache read, cache write)
  - Recorded in: `usage_counter`, `usage_model_counter` (totals); `cost_hour` (per hour, new)
- Type: `vcpu`
  - Kind: computed
  - Formula and rate: vCPUs the VM reserved x the session's share of the time it was held (vCPU-ms) / 3 600 000 x the vCPU-hour price
  - Recorded in: `reservation_counter` (totals); `cost_hour` (new)
- Type: `memory`
  - Kind: computed
  - Formula and rate: MiB reserved x held ms / (1024 x 3 600 000) x the GiB-hour price
  - Recorded in: as `vcpu`
- Type: `disk`
  - Kind: computed
  - Formula and rate: GiB reserved x held ms / (730 x 3 600 000) x the GiB-month price
  - Recorded in: as `vcpu`
- Type: `mac`
  - Kind: computed
  - Formula and rate: held ms of a dedicated Mac / 3 600 000 x the hour price
  - Recorded in: as `vcpu`
- Type: `egress`
  - Kind: computed
  - Formula and rate: bytes of network egress of a session or work VM (increase of `net_tx_bytes`, folded when its 5-minute bucket becomes final) / 2^30 x the GiB price
  - Recorded in: `reservation_counter` (totals, by the rollup fold); `cost_hour` (new)
- Type: `tokens`
  - Kind: real
  - Formula and rate: tokens x the price list's USD per million tokens of the model (default entry without one) x the factor of the access kind (`platform`, `operator`; `own` is free), rounded once, half-even
  - Recorded in: `hub.charge` (`kind` `tokens`, `quantity.model`)
- Type: `runtime`
  - Kind: real
  - Formula and rate: runtime ms x the price list's USD per VM hour of the size (`session`, `standard`, `large`, `xlarge`, `mac`) / 3 600 000, rounded once, half-even; only platform devices
  - Recorded in: `hub.charge` (`kind` `runtime`)

Each market price applies from its `valid_from` on and keeps its source (provider, product, region, price list
address, day read; `GET /v1/orgs/{org}/market-prices`); consumption keeps the price of its time (`price_id`).
A quantity
for which no price was in force is named "without a price" and left out of the amounts, as in ADR-477.

**The rates and where they come from.**
No rate is a constant of the code or the client; the overview names the rates
of its span in `rates` (one person's answer names none):

- Rate: vCPU-hour, GiB-hour of memory, GiB-month of disk, hour of a dedicated Mac, GiB of egress (computed)
  - Source: the public on-demand price list of a cloud provider, read by the operator and entered with its provider, product, region, price list address and the day it was read (`agent-hub consumption price add`, audited as `consumption.price_added`; a valid-from never in the past)
  - Kept in: `hub.market_price` (pico-USD per unit, exact; `agent_hub.consumption.prices`)
  - Named in the overview: `rates.market_prices`: every entry in force somewhere in the span, as `GET /v1/orgs/{org}/market-prices` shows it - only to an admin (the rule of that route, ADR-477 §7; "Who sees what" below)
- Rate: tokens (computed)
  - Source: per `usage` item: the provider's reported cost (`provider`, only the platform's OpenRouter access reports it), else the model catalog's list price of the tokens (`list_price`, `AGENT_HUB_MODEL_CATALOG`), else the subscription equivalent (`subscription_equivalent`)
  - Kept in: the `cost_micro_usd` of `usage_counter`, `usage_model_counter` and `cost_hour`
  - Named in the overview: `rates.token_bases`: the bases of the span's sessions
- Rate: tokens and runtime (real)
  - Source: the platform's price list (12-billing.md §2, ADR-062): USD per million tokens per model with a default entry, the factor per access kind, USD per VM hour per size; a new version applies from its `valid_from`
  - Kept in: `hub.price_list` (versions); each charge keeps its `price_version`
  - Named in the overview: `rates.price_list_versions`: the versions of the span's charges

The amount of a resource row is `quantity x price_pico_usd / (10^6 x the unit's divisor)`, rounded once per row
(`prices.AMOUNT_SQL`); the divisors are those of the table above (3 600 000 ms per hour, 1024 MiB per GiB, 730 hours
per month, 2^30 bytes per GiB).

Not priced and therefore no cost type: the **measured** CPU and memory use (`metric_total`: the equivalent prices the
reservation, ADR-477 §2), the runtime itself (`held` ms is shown as a quantity beside the amounts), and the hub's own
storage (`agent_hub.storage`: sizes per table, not per task, no price).
The subscription quota estimates of ADR-103 are
shares of a flat fee, not costs; the page links "Who used how much" for them.

### 3. The responsible person

Every task belongs to exactly one person, computed by the hub at read time from stored data (a change of the assignee
moves the task's costs at the next read; nothing that can change is copied):

```sql
-- acting(x): the person of an agent, else x itself (agent_hub.agents.store.acting_user)
-- acting(x) = COALESCE((SELECT a.user_id FROM hub.agent a WHERE a.id = x), x)
responsible(t) = COALESCE(
  acting(t.assignee_id),                                   -- 1. the assignee
  CASE WHEN t.request_operation_id IS NOT NULL             -- 2. the person who opened the task:
       THEN acting(t.owner_id)                             --    a task captured by person.request: its owner
       ELSE acting(first_meta_author(t)) END,              --    else the author of its first task.meta by a user or
                                                           --    an agent (scope_seq order, as ADR-715)
  acting(t.owner_id))                                      -- 3. the task's owner (NOT NULL)
```

`task.owner_id` is never null, so every task has a person and there is **no group "unknown"**.
An assignee that is an
account of an agent alone (ADR-071, no person behind it) stays that account: it is a member of the organization with
its own name in the member list.

**The opener is kept with the task.**
The author of a task's first `task.meta` never changes: no `task.meta` is ever changed or removed (the table refuses both, and no retention takes one), a new one comes after it in the order of `scope_seq`, and a task never leaves its workgroup.
Looking it up in `hub.event` for every task without an assignee took 15 to 17 ms for the 18,400 tasks of one request, so the hub keeps it in `hub.task.opener_id` (hub migration `20261226141110_task_opener`).
It is written in the statement that creates the task, by the same SQL as the lookup (`agent_hub.costs.attribution.first_meta`).
The migration fills nothing: the job `costs.openers` goes over all tasks once a day, 200 per step, and enters the opener where it is missing, with a pause of 50 ms after each step that found one to enter.
A step reads the missing openers without a lock.
Only when there is one does it write, in a short transaction of its own that takes the global audit lock before the task rows, the lock order of every writer of `hub.task` (`agent_hub.sessions.taskstate`).
It only tries that lock and never waits for it; what it could not enter, a later pass enters.
At 36,800 tasks without an opener a write held the audit lock 5.7 ms in the median and 8.0 ms at most, and a read took at most 2.4 ms.
Until then the read looks the event up as before, so every answer is right at any time and the same to the byte.
A captured task and a task without such an event keep no opener.

Real charges without a task (the share of a per-device DFX key no session reported, 12-billing.md; `charge.task_id`
null) belong to no person.
They count in the organization's totals, its split by type and its course, and are shown
once as "Charged without a task" beside the people - never as a person and never as "unknown".

### 4. The new recording: computed costs per hour (`hub.cost_hour`)

A new table (hub migration `20261212093011_cost_hour`, created with `scripts/new_migration.py hub cost_hour`):

- Column: `hour`
  - Type: timestamptz, CHECK `extract(epoch FROM hour) % 3600 = 0`
  - Meaning: the UTC hour
- Column: `session_id`, `task_id`, `org_id`, `wg_id`
  - Type: uuid NOT NULL
  - Meaning: the session and, copied from it, its task, organization and workgroup (a session never moves)
- Column: `source`
  - Type: text CHECK IN (`tokens`, `held`, `vcpu`, `memory`, `disk`, `mac`, `egress`)
  - Meaning: the type
- Column: `model_id`
  - Type: text NOT NULL DEFAULT `''`
  - Meaning: `tokens`: the model (the item's, else the session's; `''` when neither is known); else `''`
- Column: `price_id`
  - Type: bigint NOT NULL DEFAULT 0
  - Meaning: the market price in force (0: none, or `tokens`/`held`)
- Column: `quantity`
  - Type: bigint NOT NULL DEFAULT 0, ≥ 0
  - Meaning: `tokens`: input + output + cache read + cache write; the others the unit of `reservation_counter` (ms, vCPU-ms, MiB-ms, GiB-ms, bytes)
- Column: `value_micro_usd`
  - Type: bigint NOT NULL DEFAULT 0, ≥ 0
  - Meaning: `tokens`: the summed `cost_micro_usd` deltas; else 0 (priced at read with `market_price`)
- Column: `spread`
  - Type: boolean NOT NULL DEFAULT false
  - Meaning: true for the rows the migration back-filled (below)

Primary key (`hour`, `session_id`, `source`, `model_id`, `price_id`, `spread`); indexes (`org_id`, `hour`) and
(`session_id`); a row other than `tokens` has `model_id` `''` and `value_micro_usd` 0 (CHECK).
Additive (an update only
adds, `02-data-model.md` §2.10); the writer may select, insert and update, never delete (E-66); exported by the backup
with the session rows.
A delta of nothing (no counted token, no value, no quantity) writes no row
(`agent_hub.costs.record`).

The rows are written in the same transaction as the counters they mirror, so the hour table and the totals of ADR-477
always agree:

- the `usage` item (`agent_hub.usage.outbox.handle_usage`): its token delta and `cost_micro_usd` delta to the hour of
  the request: the item's `at`, never after the hub's receive time and never before the session's start - the time
  the real token charge of the same item is booked at (`agent_hub.billing.outbox.book_tokens`), so an outbox that
  delivers late puts the computed and the real costs of a request into the same hour and period
  (`agent_hub.costs.record.request_time`; an item without `at`: the receive time);
- the `runtime` item (`agent_hub.consumption.outbox.record_reservation`): every row it adds to `reservation_counter`,
  split over the UTC hours `[from, to)` covers in proportion to their length (largest remainder, as
  `prices.shares`), so the parts add up to the item's quantity; a resource whose price changes inside the interval is
  split over the hours of the part its price was in force.
  The split measures each part in microseconds and gives
  every part a share, also one of nothing: a market price starts at any microsecond, so a part may be shorter than the
  item's milliseconds (a price starting inside an item of one millisecond, or two prices around a whole hour).
  The
  split on `develop` measured each part as `int((until - begin).total_seconds() * 1000)`: an item whose parts were all
  shorter than a millisecond gave its whole quantity to the last price, and it is now split by the exact length of its
  parts.
  The float rounding of that measure also lost up to one millisecond per part on some lengths of whole
  milliseconds (4 095 ms measured 4 094, as did 23 602 of the lengths up to one hour); the exact split corrects this,
  so the shares of an item with price changes inside it may move by up to one millisecond per price change, and the
  item's total is unchanged.
  The changed split applies only to items booked after it: the `reservation_counter` rows
  written before keep their stored shares, nothing is recomputed, and a later item only adds its own shares to them
  (`tests/platform/hub/billing/test_reservations.py`, `test_a_counter_row_written_before_is_only_added_to`).
  **One item is at most one hour** (`to - from`), the
  bound of the contract (`contracts/outbox/objects.json` `body_runtime`): the runner sends a longer gap in pieces of
  one hour (`agent_runner.billing.meter.pieces`, `MAX_ITEM_MS`), and the base handler
  `agent_hub.billing.outbox.book_runtime` refuses a longer interval (`request_invalid`, `MAX_INTERVAL`) before this
  extension writes anything - the outbox's normal way for an invalid item: it is acknowledged as rejected and the device's sequence goes on.
  So one item writes
  at most two hour rows per resource and price (an hour crossing a whole hour), whatever its `from` claims; without the
  bound, an item over a year wrote 26 283 rows.
  Refusing rather than clamping the split changes nothing an item of the
  runner books (every one is within the bound), and an item that breaks the contract books no charge and no counter
  either, instead of a counter whose hours would be invented;
- the egress fold (`agent_hub.monitoring.rollup`, `EGRESS_HOURS` beside `EGRESS_FOLD`): the bytes of each folded bucket to the hour of the
  bucket's start, at the price of that start.
  Egress therefore reaches the hour table when its bucket becomes final,
  up to 7 hours late; the answer names `egress_through` (the fold cursor).

The amount of a resource row is `prices.AMOUNT_SQL` over that row, rounded once per row.
The task's figures of ADR-477
round once per `reservation_counter` row, so an organization's sum can differ from the sum of its tasks' equivalents by
at most one micro-USD per hour row; the page of a task stays that task's figure.

**History before the migration.**
The migration back-fills every session's existing totals once, with `spread = true`:
the `usage_model_counter` rows (and the rest of `usage_counter` no model was reported for, as `model_id` `''`) and the
`reservation_counter` rows (summed per resource and price), each spread evenly over the UTC hours of the session's life
(`created_at` to `ended_at`, for a running session to `usage_counter.updated_at` or the migration time; an end exactly on
a whole hour does not open that hour), the remainder to the last hour; an hour whose even share is 0 gets no row.
Totals
are then complete for every period; the course before `recorded_since` - the time the migration was applied,
`hub.schema_version.applied_at` of version 20261212093011 - is an even spread, and the page and the tool say so where a
period reaches back before it.

### 4a. The kept sums per UTC day

A session with a VM writes five hour rows per hour, so 25 sessions around the clock are 276,000 rows in the longest span of 92 days.
Summing them took about 210 ms for one request, and single requests passed 100 ms at 90,000 rows already ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)).
Since the hub migration `20261226115850_cost_day` the hub keeps the sums of whole UTC days, and a request reads the hour rows only for the hours before the first and after the last whole day of its span (`agent_hub.costs.kept`).
`hub.cost_hour` stays the record: no row of it changes, and every kept sum can be computed from it again.

**The write.**
Three statement triggers on `hub.cost_hour` insert the difference a statement makes into `hub.cost_day_delta`, one row per hour row it changes, in the writer's transaction.
They cover every writer: the `usage` and `runtime` items, the egress fold, a correction, a deletion and the previous hub code.
A writer only inserts, so two sessions of one organization never wait for each other and no lock order changes, the pattern of `hub.session_open_delta`.
The difference holds the amount the read computes: `prices.AMOUNT_SQL` over the row, rounded once per row.
A market price never changes (`hub.market_price` is append-only, a new price has a new ID), so the amount of an hour row changes only with the row itself, also when a later price replaces the price ID 0.

**The sums.**
The job `costs.days` moves the differences into the sums every 10 s, at most 500 per transaction, under an advisory lock; it is their only writer.
One statement deletes the differences and adds them, so a request's snapshot sees a difference or the sums that took it in, never both and never neither.

- `hub.cost_day`: per organization, day and type, as 24 running sums over the hours of the day.
  A calendar day of any time zone is cut out of two UTC days by subtracting two of them; a zone with a half-hour offset needs no finer cut, because a day holds the hours whose start lies in it (section 5).
- `hub.cost_day_task`: per organization, day and task, a column per type; the responsible person is found at the read, as before.
- `hub.cost_day_task_hours`: the running sums of a task's amounts, read only for a person's course in a zone whose midnight lies inside a UTC day.
- `hub.cost_day_session`, `hub.cost_day_model`, `hub.cost_day_task_model`: the tokens and their value per session (for the token bases), per model, and per task and model (for a person's models).

**The answers are the same to the byte.**
All kept figures are whole numbers (micro-USD, tokens, milliseconds, MiB-ms), and a sum of sums of the same whole numbers is their sum; nothing is rounded before the one rounding per hour row the read always did.
`tests/platform/hub/costs/test_kept.py` compares every request of the three routes with the answer read from the hour rows, over random rows, corrections, a price that arrives later and deletions, before, between and after the folds.

**The backfill.**
The migration sums nothing.
It enters every organization that has hour rows as `building` in `hub.cost_day_org`, and the job then sums one organization and day per transaction, 11 ms each and 37 ms at most, with a pause of 50 ms after each.
An organization with 92 days is through after about 6 s.
Until its last day is summed, its requests read the hour rows as before this change: the answers are right and take as long as before.
An organization whose costs are read while it is `building` goes first: the hub's process remembers it, a restart forgets it until the next read.

**A deviation and its repair.**
Once a day the job compares every day's sums of an organization with its hour rows, one day per transaction.
It takes every day with an hour row or with a row in any of the kept tables, so a wrong row that stands in one of them alone is found as well.
A difference is written to the hub's log (`costs.day_drift` with the day and the number of rows), counted in `hub.cost_day_org.drifts` with its time in `drift_at`, and repaired by summing that day again.
To build an organization's sums anew by hand, set its row to `building` with `cursor_day` null ([runbook](../runbooks/export-restore.md) section 4); its requests read the hour rows until the job is through.
A restore writes no difference, because it may write the hour rows before the market prices: it marks the organization `building` as the migration does, and no export carries the kept tables.

**The time.**
In a work VM with 1 core and PostgreSQL 16, 276,000 hour rows, 18,400 tasks of three hours, another model every hour, 10,000 charges, the median request before and after:

- the overview with every person and task 217 and 55 ms; a page of its people 150 and 35 ms;
- a person's costs 137 and 42 ms; those of one person responsible for every task 359 and 52 ms;
- those of a person with 45 per cent of the tasks, the slowest share, 65 ms after;
- the AI value overview with every person and task 102 and 36 ms.

Without an assignee on any task, and with the opener kept (section 3), these requests take as long as with one: the overview 56 ms, 72 with the lookup, and the AI value 39 ms, 54 with it.

With sessions of eight hours (6,900 tasks) the overview with every person and task takes 33 ms instead of 172.
Of 5,040 requests four took longer than 100 ms, the slowest 134 ms, and so did three of 5,040 runs of a statement of 47 ms that reads no table, measured in turn with them (slowest 107 ms).
The cause of these single slow requests is not proven, and they are not repaired ([V-PR2839](../hub-call-inventory/M-PR4525.md)).
What was seen beside the four points to the machine: three waited 42 to 78 ms for the only core, and the fourth needed 1.6 times its usual processor time ([F-PR2839](../hub-call-inventory/F-PR2839.md)).
A `usage` item writes 0.10 instead of 0.055 ms (median, one hour row), a `runtime` item with its four rows 0.18 instead of 0.12 ms.

### 5. The answers

`GET /v1/orgs/{org}/costs` (the overview) and `GET /v1/orgs/{org}/costs/people/{user}` (one person's tasks), right
`org:member`, read-logged (`read.org.costs`, `read.org.costs.person`), only while the feature `cost_monitoring` is on;
contract in [03-api.md §4.11b](../spec/03-api.md#411b-cost-monitoring).
Every figure, share and order is the hub's,
summed in SQL over `cost_hour` and its kept sums (section 4a), `charge`, `market_price`, `task`, `event` and `agent` of one snapshot (`REPEATABLE
READ`); the clients compute nothing (CONTRIBUTING "The frontend shows what the database holds", E-58).

- **The span** is half open, `[from, to)`, with `from` widened down to its UTC hour: the hour rows whose hour starts in
  it and the charges whose `at` lies in it.
  At most 92 days; hour buckets for at most 7 days; both measured as asked.
  The span an answer names is accepted when it is asked again, although the widening may have made it up to an hour longer than the limit: it is the same span, so it sums nothing more.
  The buckets are the hours, or the calendar days of the caller's `tz` (a day holds the hours whose start lies in it).
  `today` is exactly the caller's day: where its midnight lies inside a UTC hour (a half-hour zone) that hour belongs
  to the day before, so the span starts with the next whole hour (and is empty until then) - one day bucket, today's.
- **Types** are listed in `by_type` only when they have a quantity or an amount in the span.
- **A cost** is a real or computed amount above 0: a task with only held time or quantities without a price is neither
  counted (`totals.tasks`, `totals.people`) nor listed; its quantities stay in the totals.
  This rule applies to tasks
  and people only: a model is listed and counted (`models_count`) when it has tokens or a charge in the span, also
  with amounts of 0, because its token quantity is useful.
- **The orders are the hub's**, the clients order nothing: `people_sort` (computed, real, tasks), `tasks_sort` and a
  person's `sort` (computed, real, number), `models_sort` of both answers (computed, real, tokens; the unknown model
  always last), each `<key>_desc|asc`, default `computed_desc`, ties by the computed and real amounts (descending)
  and the ID, so every order is total.
  There is no search parameter: the hub reads no name and no title, so the
  clients search the rows they hold.
- **Caps** are named, never silent: `limits` gives the caps an answer cut its lists at (overview people 10 or 10 000
  with `people=all`, tasks 10 or 1000 with `tasks=all`, models 1000; a person's page 50 tasks and 1000 models),
  `people_more` / `tasks_more` / `models_count` the numbers before the cut, and `people_truncated` /
  `tasks_truncated` / `models_truncated` when a full list was cut - a client copies no constant.
- **`recorded_since`** and **`egress_through`** (the fold cursor) may be null: without the migration's row, before
  the first fold.
- **Pages** of a person's tasks: 50 at a time in the order `sort`, `next` / `before` the opaque cursor
  `<sort value>_<computed_micro_usd>_<real_micro_usd>_<task_id>` of the last task shown, valid with the same `sort`.
- **Refusals:** a malformed path ID (organization or user) is `404 not_found` first; then every parameter's form is
  checked, for anyone (`400 request_invalid` with its pointer - the form of a request tells nothing of the
  organization); then `404 not_found` alike for a caller who is no active member or an unknown organization, and
  while the feature is off (the routes do not exist).

**Who sees what.**
Every active member of the organization sees the whole organization's figures, every person with
their figures, as ADR-896 gives every member of a workspace its whole use.
A task of a workgroup the caller does not
read is listed with its figures and number, `readable: false`, without a link to it (the client opens no title it
cannot read).
The hub sends user IDs, never names (ADR-073); the clients name people from the organization's member
list.
The market price list with its sources stays the admins' (ADR-477 §7, `GET /v1/orgs/{org}/market-prices` is
`org:admin`): the overview sends `rates.market_prices` only to an admin (`agent_hub.orgs.rights.can` with
`org:admin`, the check of that route) and leaves the field out for every other member - absent, not empty, because an
empty list says that no market price was in force.
The amounts priced with them are the same for every member.

### 6. The feature switch

`cost_monitoring` in `src/agent_hub/features.json` (ADR-906 §11), one line per environment.
While it is off the hub is built without both routes (their paths answer like unknown paths), the web client leaves the
routes `/o/:org/costs…` out of its router and hides the navigation entry, and the agent tool's `costs` commands ask
`GET /v1/config` first and end as `hub_refused` with `reason` `cost_monitoring_off`.
The recording of §4 is **not**
behind the switch: it only adds rows, and a period switched on later must already have its history.

### 7. Web and agent tool

- Web, six routes: `/o/:org/costs` (overview), `/o/:org/costs/people` (every person), `/o/:org/costs/people/:user`
  (one person's tasks), `/o/:org/costs/people/:user/models` (every model of that person), `/o/:org/costs/tasks` (every
  task of the period by cost), `/o/:org/costs/models` (every model);
  [06-web.md §9.3](../spec/06-web.md#93-cost-monitoring-oorgcosts).
  The overview shows five rows per list (calm page height, C2), the period as radio buttons, the formulas in the
  shared `Explain` sheet (for an admin with a link to the market price list of the section "Credit and usage", the
  one place of that list; for another member the formula alone), "Charged without a task" once under the real
  figure, and a task the caller does not read as
  "Task #N · not readable for you".
  Every full list orders by the hub's sort parameters, searches the rows it holds
  (`#q=`), takes "Show all {n}" and its cut from the hub (`people_more`, `tasks_more`, `models_count`, `limits`,
  `*_truncated`).
- Agent tool: `agent-platform costs overview --org <org> [--period today|7d|30d|range] [--from] [--to] [--bucket
  hour|day] [--tz] [--all-people] [--all-tasks] [--people-sort] [--tasks-sort] [--models-sort]` and
  `agent-platform costs person --org <org> --user <user> [same period options] [--sort] [--models-sort] [--before]`;
  `--from`/`--to` take any ISO-8601 instant with a zone and are sent in the hub's form (UTC, milliseconds); the hub's
  answer as it is, each person with the name the organization's member list gives where the tool opens it.

## Consequences

- One hour row per session, type, model and price for every hour a session consumed: about 10 rows per active session
  hour.
  The reads filter by (`org_id`, `hour`) and stay bounded by the period (at most 92 days); whole UTC days come from the kept sums (section 4a).
- The money figures of the overview, of a person and of the AI value are read from sums the hub keeps beside the record.
  A daily comparison with the record finds, counts and repairs a deviation (section 4a).
- The course before the migration is an even spread and says so; from the migration on it is exact to the hour (egress
  to the final 5-minute bucket).
- A change of a task's assignee moves its whole cost to the new person at the next read - also costs of earlier days.
  That is the owner's rule "assignee, else opener"; who prompted a session is a different question (`triggered_by`,
  ADR-083; `charge_person_daily`), not used here.
- Contract change COST-MON: two new routes, the feature `cost_monitoring` in `features` of `GET /v1/config`.

## Open points

Three decisions of the owner; the hub, the page and the tool are built as described above until the owner decides.

1. Real and computed costs are shown side by side and never added (§1).
   Should one "total" figure exist, and if so,
   which (for example real where charged, else computed)?
2. Charges without a task (§3) are shown as "Charged without a task" and belong to no person.
   Alternative: attribute
   them to the organization's founder or an admin.
3. Costs follow the current assignee (consequence 3).
   Alternative: freeze the person per hour at recording time.

## Alternatives considered

- **Sum the per-session counters at read time and place them at the session's start or end.**
  No new table, but a
  session that runs for days lands on one day, and "today" misses the consumption of sessions started yesterday.
  The
  owner asked for a real course; rejected.
- **Read the token rows from `hub.token_usage` (ADR-896 §8) instead of booking them into `cost_hour`.**
  The same
  `usage` item writes both, but `token_usage` serves a different job (the token use per hour of a workspace by person
  and access kind) and does not fit this one: its slot is the request time clamped to the receive time only, while the
  real token charge (`agent_hub.billing.outbox.book_tokens`) and `cost_hour` also clamp it to the session's start, so
  only `cost_hour` puts the computed and the real costs of every request into the same hour; its history before its
  migration holds only subscription-served requests, with no value (`cost_micro_usd` 0), whereas `cost_hour`
  back-fills every session's complete token totals with their value (§4); and it holds no resources, so the
  overview would read two tables of different grains (five minutes by person, hour by session with task and
  workgroup) instead of one indexed query over `(org_id, hour)`.
  Kept: `cost_hour` books its own token rows.
- **Update the kept sums in the writer's transaction instead of folding differences (section 4a).**
  Every session of an organization would then update the same row of its day, so the pushes of all devices would wait for each other, and two of them that touch their rows in different orders would end in a deadlock.
  Rejected for the pattern `hub.session_open_delta` already has.
- **Keep sums per hour instead of per day (section 4a).**
  One row per organization, hour, task and type is as many rows as the hour table has for tasks with one session.
- **Keep the sums per person (section 4a).**
  The person follows the current assignee also for earlier days, so a change of one task would rewrite its whole history.
- **Use `metric_rollup` for vCPU and memory.**
  The rollups hold the measured use, not the reservation the equivalent
  prices, they are not per task beyond 7 hours and leave the live tables after 90 days.
- **Sum in the browser from `task overview` pages.**
  Forbidden by CONTRIBUTING and E-58, and page-capped.
- **Attribute by `triggered_by`.**
  Answers "who prompted", not "whose task"; the owner named assignee and opener.

## Deviation from DESIGN.md

None.
